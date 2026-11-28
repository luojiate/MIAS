"""MIAS fat-segmentation dataset (processd_img + inner/outer labels)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal

import numpy as np
import torch
from torch.utils.data import Dataset

Target = Literal["inner", "outer"]

LABEL_DIRS = {
    "inner": "inner_fat_label",
    "outer": "outer_fat_label",
}


class FatSegDataset(Dataset):
    def __init__(
        self,
        img_root: Path | str,
        ids: list[str],
        target: Target = "inner",
        size: int = 256,
        augment: bool = False,
        transform: Callable | None = None,
    ):
        self.img_dir = Path(img_root) / "processd_img"
        self.lbl_dir = Path(img_root) / LABEL_DIRS[target]
        self.ids = ids
        self.size = size
        self.augment = augment
        self.transform = transform
        missing = [i for i in ids if not (self.img_dir / f"{i}.png").is_file()]
        if missing:
            raise FileNotFoundError(f"Missing images e.g. {missing[:3]}")

    def __len__(self) -> int:
        return len(self.ids)

    def _read(self, path: Path) -> np.ndarray:
        from PIL import Image
        img = Image.open(path).convert("L")
        return np.array(img)

    def _resize(self, arr: np.ndarray, size: int, nearest: bool = False) -> np.ndarray:
        from PIL import Image
        im = Image.fromarray(arr)
        im = im.resize((size, size), resample=Image.NEAREST if nearest else Image.BILINEAR)
        return np.array(im)

    def _augment(self, image: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        from PIL import Image
        if np.random.rand() < 0.5:
            image = np.fliplr(image).copy()
            mask = np.fliplr(mask).copy()
        if np.random.rand() < 0.5:
            angle = float(np.random.uniform(-20, 20))
            image = np.array(Image.fromarray(image).rotate(angle, resample=Image.BILINEAR, fillcolor=0))
            mask = np.array(Image.fromarray(mask).rotate(angle, resample=Image.NEAREST, fillcolor=0))
        return image, mask

    def __getitem__(self, idx: int):
        stem = self.ids[idx]
        image = self._read(self.img_dir / f"{stem}.png")
        mask = self._read(self.lbl_dir / f"{stem}.png")
        image = self._resize(image, self.size, nearest=False)
        mask = self._resize(mask, self.size, nearest=True)
        if self.augment:
            image, mask = self._augment(image, mask)
        image = image.astype(np.float32) / 255.0
        mask = (mask.astype(np.float32) > 127).astype(np.float32)
        x = torch.from_numpy(image)[None, ...]  # 1xHxW
        y = torch.from_numpy(mask)[None, ...]
        if self.transform:
            x, y = self.transform(x, y)
        return x, y, stem


def list_ids(img_root: Path | str) -> list[str]:
    img_dir = Path(img_root) / "processd_img"
    ids = sorted(p.stem for p in img_dir.glob("*.png"))
    return ids


def split_ids(ids: list[str], seed: int = 42, val_ratio: float = 0.15, test_ratio: float = 0.15):
    rng = np.random.default_rng(seed)
    ids = list(ids)
    rng.shuffle(ids)
    n = len(ids)
    n_test = int(round(n * test_ratio))
    n_val = int(round(n * val_ratio))
    test_ids = ids[:n_test]
    val_ids = ids[n_test : n_test + n_val]
    train_ids = ids[n_test + n_val :]
    return train_ids, val_ids, test_ids
