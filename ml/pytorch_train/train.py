"""Train MIAS fat segmentation with PyTorch.

Examples:
  python train.py --target inner --model efficient_transunet --variant B3 --epochs 200
  python train.py --target outer --model efficient_transunet --variant B0 --epochs 200
  python train.py --target inner --model unet --epochs 100
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import torch
from torch.utils.data import DataLoader
from tqdm import tqdm

from dataset import FatSegDataset, list_ids, split_ids
from losses import BCEDiceLoss, dice_coeff
from model_unet import UNet
from model_efficient_transunet import build_efficient_transunet


def evaluate(model, loader, device, criterion):
    model.eval()
    total_loss = 0.0
    total_dice = 0.0
    n = 0
    with torch.no_grad():
        for x, y, _ in loader:
            x = x.to(device)
            y = y.to(device)
            logits = model(x)
            loss = criterion(logits, y)
            bs = x.size(0)
            total_loss += loss.item() * bs
            total_dice += dice_coeff(logits, y).item() * bs
            n += bs
    return total_loss / max(n, 1), total_dice / max(n, 1)


def build_model(args):
    if args.model == "unet":
        return UNet(in_channels=1, out_channels=1, base=args.base)
    if args.model == "efficient_transunet":
        return build_efficient_transunet(args.variant)
    raise ValueError(args.model)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--img-root", type=Path, default=Path(r"D:\Users\JayChang\Desktop\文件與專案\MIAS\dev\img"))
    ap.add_argument("--out-dir", type=Path, default=Path(r"D:\Users\JayChang\Desktop\文件與專案\MIAS\dev\ml\pytorch_runs"))
    ap.add_argument("--target", choices=["inner", "outer"], required=True)
    ap.add_argument("--model", choices=["unet", "efficient_transunet"], default="efficient_transunet")
    ap.add_argument("--variant", default="B0", help="EfficientTransUNet compound variant B0..B4")
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--size", type=int, default=256)
    ap.add_argument("--base", type=int, default=32)
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"device={device} target={args.target} model={args.model} variant={args.variant}")

    ids = list_ids(args.img_root)
    train_ids, val_ids, test_ids = split_ids(ids, seed=args.seed)
    if args.smoke:
        train_ids, val_ids, test_ids = train_ids[:16], val_ids[:4], test_ids[:4]
        args.epochs = min(args.epochs, 1)
        args.batch_size = min(args.batch_size, 2)

    tag = f"{args.target}_{args.model}"
    if args.model == "efficient_transunet":
        tag += f"_{args.variant.upper()}"
    run_dir = args.out_dir / f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "split.json").write_text(
        json.dumps({"train": train_ids, "val": val_ids, "test": test_ids}, indent=2),
        encoding="utf-8",
    )
    (run_dir / "args.json").write_text(json.dumps({k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()}, indent=2), encoding="utf-8")

    train_ds = FatSegDataset(args.img_root, train_ids, target=args.target, size=args.size, augment=True)
    val_ds = FatSegDataset(args.img_root, val_ids, target=args.target, size=args.size, augment=False)
    test_ds = FatSegDataset(args.img_root, test_ids, target=args.target, size=args.size, augment=False)

    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True, num_workers=args.num_workers, pin_memory=device.type == "cuda")
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False, num_workers=args.num_workers, pin_memory=device.type == "cuda")
    test_loader = DataLoader(test_ds, batch_size=args.batch_size, shuffle=False, num_workers=args.num_workers, pin_memory=device.type == "cuda")

    model = build_model(args).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"params={n_params/1e6:.2f}M batch={args.batch_size}")

    criterion = BCEDiceLoss(bce_weight=0.5)
    opt = torch.optim.Adam(model.parameters(), lr=args.lr)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(opt, mode="min", factor=0.5, patience=15, min_lr=1e-6)

    history = []
    best_val = float("inf")
    best_path = run_dir / f"{args.model}_{args.target}_best.pt"
    if args.model == "efficient_transunet":
        best_path = run_dir / f"efficientTransUnet{args.variant.upper()}_{args.target}_best.pt"

    for epoch in range(1, args.epochs + 1):
        model.train()
        running = 0.0
        running_dice = 0.0
        n = 0
        pbar = tqdm(train_loader, desc=f"epoch {epoch}/{args.epochs}", leave=False)
        for x, y, _ in pbar:
            x = x.to(device, non_blocking=True)
            y = y.to(device, non_blocking=True)
            opt.zero_grad(set_to_none=True)
            logits = model(x)
            loss = criterion(logits, y)
            loss.backward()
            opt.step()
            bs = x.size(0)
            running += loss.item() * bs
            running_dice += dice_coeff(logits.detach(), y).item() * bs
            n += bs
            pbar.set_postfix(loss=running / n, dice=running_dice / n)

        train_loss = running / max(n, 1)
        train_dice = running_dice / max(n, 1)
        val_loss, val_dice = evaluate(model, val_loader, device, criterion)
        scheduler.step(val_loss)
        row = {
            "epoch": epoch,
            "train_loss": train_loss,
            "train_dice": train_dice,
            "val_loss": val_loss,
            "val_dice": val_dice,
            "lr": opt.param_groups[0]["lr"],
        }
        history.append(row)
        print(
            f"epoch {epoch}: train_loss={train_loss:.4f} train_dice={train_dice:.4f} "
            f"val_loss={val_loss:.4f} val_dice={val_dice:.4f} lr={row['lr']:.2e}"
        )
        (run_dir / "history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")

        if val_loss < best_val:
            best_val = val_loss
            torch.save(
                {
                    "model": model.state_dict(),
                    "target": args.target,
                    "arch": args.model,
                    "variant": args.variant.upper() if args.model == "efficient_transunet" else None,
                    "size": args.size,
                    "epoch": epoch,
                    "val_loss": val_loss,
                    "val_dice": val_dice,
                },
                best_path,
            )
            print(f"  saved best -> {best_path}")

    ckpt = torch.load(best_path, map_location=device, weights_only=False)
    model.load_state_dict(ckpt["model"])
    test_loss, test_dice = evaluate(model, test_loader, device, criterion)
    summary = {
        "target": args.target,
        "arch": args.model,
        "variant": args.variant.upper() if args.model == "efficient_transunet" else None,
        "best_val_loss": best_val,
        "best_val_dice": ckpt.get("val_dice"),
        "test_loss": test_loss,
        "test_dice": test_dice,
        "best_path": str(best_path),
        "device": str(device),
        "params": n_params,
        "n_train": len(train_ids),
        "n_val": len(val_ids),
        "n_test": len(test_ids),
        "epochs": args.epochs,
        "batch_size": args.batch_size,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("DONE", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
