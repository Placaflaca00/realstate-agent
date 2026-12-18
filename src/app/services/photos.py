"""Listing photos: registering them and recognizing a photo a client sends. Pure code, no AI.

Recognition has two stages:
1. Perceptual hash (64-bit fingerprint): instant, catches the same photo resized or recompressed by Telegram/WhatsApp.
2. ORB keypoints in a FLANN/LSH index + RANSAC on a shortlist: finds the photo inside a screenshot or a crop.
Thresholds were measured on resized, JPEG-30, cropped and screenshot-with-borders variants of the demo photos
(80/80 recognized) and on 200 unrelated images (0 false matches)."""
import hashlib
import io
import logging
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import imagehash
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Property, PropertyMedia
from .photo_sets import listing_photos, of_listing

logger = logging.getLogger(__name__)

PHOTOS_DIR = Path(__file__).resolve().parents[1] / "web" / "photos"
PHOTO_SUFFIXES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MAX_CLIENT_IMAGE_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # agents upload original camera/brochure files
MAX_PIXELS = 40_000_000
PHASH_SAME_PHOTO = 8      # bits of 64; the closest two different demo photos are 16+ apart
ORB_MIN_INLIERS = 40      # weakest true match measured: 69; unrelated images: 0
ORB_MIN_RATIO = 1.5       # best listing vs second best; weakest measured ratio: 1.9
DEMO_LABEL_BAND_PX = 50   # caption strip on demo illustrations, shared by all of them

Image.MAX_IMAGE_PIXELS = MAX_PIXELS


@dataclass(frozen=True)
class PhotoMatch:
    status: str  # match | ambiguous | none | invalid
    code: str | None = None
    candidates: tuple[str, ...] = ()


def open_image(data: bytes) -> Image.Image | None:
    if not data or len(data) > MAX_CLIENT_IMAGE_BYTES:
        return None
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return None
    image = image.convert("RGB")
    image.thumbnail((1600, 1600))
    return image


def fingerprint(image: Image.Image) -> str:
    return str(imagehash.phash(image))


@dataclass(frozen=True)
class PhotoFeatures:
    """What the index keeps per listing photo; cheap to cache on disk."""

    phash: int
    points: np.ndarray        # (n, 2) float32 keypoint coordinates
    descriptors: np.ndarray   # (n, 32) uint8 ORB descriptors


STORED_FEATURES = 1000    # per listing photo; keeps the index ~32 KB per photo
QUERY_FEATURES = 1500
CANDIDATES = 8            # photos that get the full geometric check
RATIO_TEST = 0.75         # best match must be clearly closer than the second best
MIN_INLIER_SHARE = 0.4    # measured: true matches ~0.97 of votes agree geometrically, unrelated images ≤ 0.5 with ≤ 7 inliers
MIN_SCALE, MAX_SCALE = 0.02, 50.0  # area scale client photo -> listing photo; a 1/3-size screenshot is ~9
MIN_COVERED_AREA = 0.01   # matched points must cover ≥ 1% of the listing photo (true matches: 40-70%)
FLANN_LSH = {"algorithm": 6, "table_number": 10, "key_size": 20, "multi_probe_level": 1}  # tuned at 1,000 photos: 183 ms, 15/15 correct, 0 false


def extract_features(image: Image.Image, ignore_bottom_px: int = 0, n_features: int = STORED_FEATURES) -> PhotoFeatures:
    gray = np.array(image.convert("L"))
    if ignore_bottom_px:
        gray = gray[:-ignore_bottom_px]
    keypoints, descriptors = cv2.ORB_create(nfeatures=n_features).detectAndCompute(gray, None)
    points = np.float32([kp.pt for kp in keypoints]).reshape(-1, 2)
    return PhotoFeatures(int(str(imagehash.phash(image)), 16), points,
                         descriptors if descriptors is not None else np.zeros((0, 32), np.uint8))


class PhotoIndex:
    """Two-stage search so a client photo is NOT compared against every listing photo one by one:

    1. One approximate-nearest-neighbour index (FLANN/LSH) over the keypoints of all listing photos.
       Each keypoint of the client photo looks up its closest stored keypoints and votes for their photo.
    2. Only the CANDIDATES photos with most votes get the expensive geometric check (RANSAC).
    Measured per client photo (synthetic worst case): 20 photos 34 ms, 300 → 68 ms, 1,000 → ~0.3 s.
    The previous one-by-one comparison took ~10 ms per stored photo (1,000 photos ≈ 10 s)."""

    def __init__(self) -> None:
        self._codes: list[str] = []
        self._features: list[PhotoFeatures] = []
        self._hashes = np.zeros(0, dtype=np.uint64)
        self._matcher: cv2.FlannBasedMatcher | None = None
        self._lock = threading.Lock()  # OpenCV matchers are not safe to use from two threads at once

    def __len__(self) -> int:
        return len(self._codes)

    def add(self, code: str, image: Image.Image, ignore_bottom_px: int = 0) -> None:
        self.add_features(code, extract_features(image, ignore_bottom_px))

    def add_features(self, code: str, features: PhotoFeatures) -> None:
        with self._lock:
            self._codes.append(code)
            self._features.append(features)
            self._hashes = np.append(self._hashes, np.uint64(features.phash))
            self._matcher = None  # rebuilt on the next search

    def _index(self) -> cv2.FlannBasedMatcher | None:
        if self._matcher is None:
            usable = [f.descriptors for f in self._features]
            if not any(len(d) for d in usable):
                return None
            matcher = cv2.FlannBasedMatcher(FLANN_LSH, {"checks": 64})
            matcher.add(usable)
            matcher.train()
            self._matcher = matcher
        return self._matcher

    def match(self, data: bytes) -> PhotoMatch:
        image = open_image(data)
        if image is None:
            return PhotoMatch("invalid")
        with self._lock:
            return self._match(image)

    def _match(self, image: Image.Image) -> PhotoMatch:
        if not self._codes:
            return PhotoMatch("none")
        # Stage 0: same photo re-sent/compressed -> perceptual hash, vectorized over all photos.
        query_hash = np.uint64(int(str(imagehash.phash(image)), 16))
        close = np.flatnonzero(np.bitwise_count(self._hashes ^ query_hash) <= PHASH_SAME_PHOTO)
        exact = sorted({self._codes[i] for i in close})
        if len(exact) == 1:
            return PhotoMatch("match", exact[0])
        if len(exact) > 1:
            return PhotoMatch("ambiguous", candidates=tuple(exact[:3]))  # the same photo is used on several listings

        index = self._index()
        query = extract_features(image, n_features=QUERY_FEATURES)
        if index is None or len(query.descriptors) < 8:
            return PhotoMatch("none")
        # Stage 1: every query keypoint votes for the photo of its nearest stored keypoint.
        votes: dict[int, list[tuple[int, int]]] = {}
        for pair in index.knnMatch(query.descriptors, k=2):
            if not pair:
                continue
            best = pair[0]
            if len(pair) == 2:
                second = pair[1]
                # Two views of the same listing compete for the same point; that is not ambiguity.
                same_listing = self._codes[best.imgIdx] == self._codes[second.imgIdx]
                if not same_listing and best.distance >= RATIO_TEST * second.distance:
                    continue  # not distinctive: such points produce random matches
            votes.setdefault(best.imgIdx, []).append((best.queryIdx, best.trainIdx))
        candidates = sorted(votes, key=lambda photo: len(votes[photo]), reverse=True)[:CANDIDATES]

        # Stage 2: geometric verification only for the shortlisted photos.
        scores: dict[str, int] = {}
        for photo in candidates:
            pairs = votes[photo]
            if len(pairs) < 8:
                continue
            src = query.points[[q for q, _ in pairs]]
            dst = self._features[photo].points[[t for _, t in pairs]]
            inliers = self._verified_inliers(pairs, src, dst, self._features[photo].points)
            if inliers:
                code = self._codes[photo]
                scores[code] = max(scores.get(code, 0), inliers)
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if not ranked or ranked[0][1] < ORB_MIN_INLIERS:
            return PhotoMatch("none")
        best_code, best_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0
        if best_score >= ORB_MIN_RATIO * max(runner_up, 1):
            return PhotoMatch("match", best_code)
        return PhotoMatch("ambiguous", candidates=tuple(code for code, score in ranked[:3] if score >= ORB_MIN_INLIERS))

    @staticmethod
    def _verified_inliers(pairs: list[tuple[int, int]], src: np.ndarray, dst: np.ndarray, stored_points: np.ndarray) -> int:
        """Inliers of a plausible transform, counting each stored point once. 0 when the fit is degenerate.

        Unrelated images can pile dozens of votes onto 4-5 "hub" points of one photo; RANSAC then fits a transform that
        collapses everything onto them (determinant ~0, no area). Real matches spread over hundreds of distinct points."""
        transform, mask = cv2.findHomography(src, dst, cv2.RANSAC, 6.0)
        if transform is None or mask is None:
            return 0
        inlier = mask.ravel().astype(bool)
        distinct = min(len({q for (q, _), ok in zip(pairs, inlier, strict=True) if ok}),
                       len({t for (_, t), ok in zip(pairs, inlier, strict=True) if ok}))
        if distinct < MIN_INLIER_SHARE * len(pairs):
            return 0
        scale = abs(float(np.linalg.det(transform[:2, :2])))
        if not MIN_SCALE <= scale <= MAX_SCALE:
            return 0
        if distinct >= 3 and len(stored_points):
            covered = cv2.contourArea(cv2.convexHull(dst[inlier]))
            width, height = np.ptp(stored_points, axis=0)
            if covered < MIN_COVERED_AREA * max(float(width * height), 1.0):
                return 0
        return distinct


def local_file(url: str) -> Path | None:
    """`/photos/DEMO-001.jpg` -> file in the website photos folder (None for remote URLs)."""
    if not url.startswith("/photos/"):
        return None
    path = (PHOTOS_DIR / url.removeprefix("/photos/")).resolve()
    return path if path.parent == PHOTOS_DIR.resolve() and path.is_file() else None


UPLOAD_MAX_SIDE_PX = 2000


def upload_image(data: bytes) -> Image.Image | None:
    """An uploaded photo as it is stored: turned as it was taken and at most UPLOAD_MAX_SIDE_PX. None when it is not a
    readable image."""
    if not data or len(data) > MAX_UPLOAD_BYTES:
        return None
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return None
    image = ImageOps.exif_transpose(image).convert("RGB")  # phone photos keep their rotation in EXIF
    image.thumbnail((UPLOAD_MAX_SIDE_PX, UPLOAD_MAX_SIDE_PX))
    return image


def save_uploaded_photo(code: str, data: bytes, photos_dir: Path | None = None) -> tuple[Path, str] | None:
    """Store a photo uploaded in the panel as <CODE>-<random>.jpg. Re-encoding drops EXIF, including GPS tags
    that would reveal the exact address. Returns (file, fingerprint), or None when it is not a readable image."""
    image = upload_image(data)
    if image is None:
        return None
    path = (photos_dir or PHOTOS_DIR) / f"{code.upper()}-{secrets.token_hex(4)}.jpg"
    image.save(path, "JPEG", quality=85, optimize=True)
    return path, fingerprint(image)


async def register_local_photos(session: AsyncSession, tenant_id, photos_dir: Path = PHOTOS_DIR) -> int:
    """Create/refresh PropertyMedia rows (with fingerprints) for files named <CODE>.jpg, <CODE>-2.jpg, ..."""
    properties = {p.reference_code.upper(): p for p in await session.scalars(select(Property).where(Property.tenant_id == tenant_id))}
    registered = 0
    files = sorted((p for p in photos_dir.iterdir() if p.suffix.lower() in PHOTO_SUFFIXES), key=lambda p: (len(p.stem), p.stem))
    for path in files:
        stem = path.stem.upper()
        code = stem if stem in properties else stem.rsplit("-", 1)[0]  # DEMO-001-2 -> DEMO-001
        if code not in properties:
            continue
        suffix = stem[len(code):].lstrip("-")
        image = open_image(path.read_bytes())
        if image is None:
            logger.warning("Skipping unreadable photo %s", path.name)
            continue
        object_key = f"local/{path.name}"
        media = await session.scalar(select(PropertyMedia).where(PropertyMedia.object_key == object_key))
        if media is None:
            media = PropertyMedia(object_key=object_key)
            session.add(media)
        prop = properties[code]
        order = 0 if not suffix else int(suffix) if suffix.isdigit() else 99
        media.property_id, media.kind, media.url = prop.id, "photo", f"/photos/{path.name}"
        media.mime_type, media.size_bytes = PHOTO_SUFFIXES[path.suffix.lower()], path.stat().st_size
        media.alt_text, media.sort_order, media.is_cover = prop.title, order, not suffix
        media.phash = fingerprint(image)
        registered += 1
    await session.flush()
    return registered


async def indexed_photos(session: AsyncSession, tenant_id) -> list[tuple[str, str]]:
    """(code, url) of every photo the bot should recognize: only listings it can offer. A building's photo is each of
    its typologies' (the bot then asks which one)."""
    rows = await session.execute(select(Property.reference_code, PropertyMedia.url)
                                 .select_from(Property).join(PropertyMedia, of_listing())
                                 .where(Property.tenant_id == tenant_id, Property.status == "disponible",
                                        PropertyMedia.kind == "photo", PropertyMedia.hidden.is_(False))
                                 .order_by(PropertyMedia.url, Property.reference_code))
    return [(code, url) for code, url in rows]


async def build_index(session: AsyncSession, tenant_id, photos: list[tuple[str, str]] | None = None) -> PhotoIndex:
    index = PhotoIndex()
    for code, url in photos if photos is not None else await indexed_photos(session, tenant_id):
        path = local_file(url)
        features = cached_features(path) if path else None
        if features is not None:
            index.add_features(code, features)
    return index


FEATURE_CACHE_DIR = Path(__file__).resolve().parents[3] / ".cache" / "photo_features"


def cached_features(path: Path, cache_dir: Path = FEATURE_CACHE_DIR) -> PhotoFeatures | None:
    """Keypoints are computed once per photo version and kept on disk, so a restart with thousands of photos is fast."""
    stat = path.stat()
    version = f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}:{STORED_FEATURES}:{DEMO_LABEL_BAND_PX}"
    cache_file = cache_dir / f"{hashlib.sha256(version.encode()).hexdigest()[:32]}.npz"
    if cache_file.is_file():
        with np.load(cache_file) as cached:
            return PhotoFeatures(int(cached["phash"]), cached["points"], cached["descriptors"])
    image = open_image(path.read_bytes())
    if image is None:
        return None
    features = extract_features(image, ignore_bottom_px=DEMO_LABEL_BAND_PX)
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.savez(cache_file, phash=np.uint64(features.phash), points=features.points, descriptors=features.descriptors)
    return features


async def listing_photo_urls(session: AsyncSession, property_id, limit: int = 5) -> list[str]:
    """A listing's photos to send, its building's included (services/photo_sets.py: the building's cover first)."""
    photos = (await listing_photos(session, [property_id])).get(property_id, [])
    return [m.url for m in photos[:limit]]
