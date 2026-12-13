"""Portable local CLIP and OCR. Cache observations by content, never by case or label."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import urllib.request

REV = "6b7c523703ae26e39be4b03774966f8571c7f523"
ROOT = f"https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/{REV}"
FILES = {
    "onnx/vision_model_quantized.onnx": "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299",
    "onnx/text_model_quantized.onnx": "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a",
    "tokenizer.json": "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd",
}
DEFAULT_HOME = Path(os.environ.get("AD_MEDIA_HOME", Path(__file__).resolve().parents[1]/".ad-media"))


def digest(path):
    key = hashlib.sha256()
    with path.open("rb") as f:
        for piece in iter(lambda: f.read(1048576), b""):
            key.update(piece)
    return key.hexdigest()


def check_models(home, fetch=False):
    for name, expected in FILES.items():
        path = home/"models"/Path(name).name
        if path.is_file() and digest(path) == expected:
            continue
        if not fetch:
            raise RuntimeError(f"Missing or invalid {path.name}. Run python3 code/vision.py --fetch.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp)/path.name
            urllib.request.urlretrieve(f"{ROOT}/{name}", staged)
            if digest(staged) != expected:
                raise ValueError(f"Checksum mismatch for {name}")
            staged.replace(path)


class MediaIndex:
    def __init__(self, home=DEFAULT_HOME):
        check_models(home)
        import cv2
        import numpy as np
        import onnxruntime as ort
        from rapidocr_onnxruntime import RapidOCR
        from tokenizers import Tokenizer
        ort.disable_telemetry_events()
        cv2.setNumThreads(1)
        self.cv, self.np = cv2, np
        self.home = home
        self.cache = home/"observations-v1"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.loaded, self.queries = {}, {}
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 3
        opts.inter_op_num_threads = 1
        self.stats = dict(assets=0, cache_hits=0, frames_encoded=0, ocr_calls=0,
                          text_calls=0, text_tokens=0, image_calls=0)
        def encoder(kind):
            path = home/"models"/f"{kind}_model_quantized.onnx"
            return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.image = encoder("vision")
        self.text = encoder("text")
        self.tokenizer = Tokenizer.from_file(str(home/"models"/"tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=77)
        self.ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)

    def encode_text(self, text):
        if text not in self.queries:
            ids = self.tokenizer.encode(text).ids
            vec = self.text.run(None, {"input_ids": self.np.array([ids], dtype="int64")})[0][0]
            self.stats["text_calls"] += 1
            self.stats["text_tokens"] += len(ids)
            self.queries[text] = vec / self.np.linalg.norm(vec)
        return self.queries[text]

    def observe(self, frame, ms):
        cv, np = self.cv, self.np
        h, w = frame.shape[:2]
        # Letterboxing retains edge text and the ends of portrait creatives.
        factor = 224 / max(h, w)
        image = cv.resize(frame, (max(1,round(w*factor)), max(1,round(h*factor))), interpolation=cv.INTER_AREA)
        nh, nw = image.shape[:2]
        top, left = (224-nh)//2, (224-nw)//2
        rgb = np.full((224,224,3), [123,117,104], dtype=np.float32)
        rgb[top:top+nh,left:left+nw] = image[:,:,::-1]
        rgb = (rgb/255 - [0.48145466,0.4578275,0.40821073])/[0.26862954,0.26130258,0.27577711]
        pixels = rgb.transpose(2,0,1)[None].astype("float32")
        vec = self.image.run(None, {"pixel_values": pixels})[0][0]
        self.stats["image_calls"] += 1
        self.stats["frames_encoded"] += 1
        # Keep OCR locations for checks on crops. Coordinates refer to the original frame.
        ocr_image = frame
        if max(w,h) < 700:
            ocr_image = cv.resize(frame, None, fx=1.5, fy=1.5, interpolation=cv.INTER_CUBIC)
        results, _ = self.ocr(ocr_image)
        self.stats["ocr_calls"] += 1
        readings = []
        for box, text, confidence in results or []:
            if confidence >= 0.55 and text.strip():
                readings.append({"text":text.strip(), "confidence":round(float(confidence),3),
                                 "top": round(min(p[1] for p in box)/ocr_image.shape[0],4),
                                 "bottom": round(max(p[1] for p in box)/ocr_image.shape[0],4)})
        return dict(ms=ms, ocr=readings, vector=(vec/np.linalg.norm(vec)).round(7).tolist())

    def extract(self, path):
        cv = self.cv
        if path.suffix.lower() != ".mp4":
            frame = cv.imread(str(path))
            if frame is None:
                raise ValueError(f"Cannot read {path.name}")
            return {"type":"image", "frames":[self.observe(frame, None)]}
        cap = cv.VideoCapture(str(path))
        frames = []
        try:
            fps = cap.get(cv.CAP_PROP_FPS)
            if fps <= 0:
                raise ValueError(f"Missing video frame rate in {path.name}")
            total = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
            target = 0
            for idx in range(total):
                if not cap.grab():
                    break
                if idx < target:
                    continue
                ok, frame = cap.retrieve()
                if not ok:
                    raise ValueError(f"Unreadable frame in {path.name}")
                ms = round(1000*idx/fps)
                frames.append(self.observe(frame, ms))
                target = idx + max(1, round(fps * (.5 if ms < 12000 else 1)))
            if not frames:
                raise ValueError(f"Empty video {path.name}")
            return {"type":"video","duration_ms":round(1000*total/fps),"frames":frames}
        finally:
            cap.release()

    def read(self, path):
        if path not in self.loaded:
            key = digest(path)
            cached = self.cache/(key+".json")
            if cached.exists():
                record = json.loads(cached.read_text(encoding="utf-8"))
                self.stats["cache_hits"] += 1
            else:
                record = self.extract(path)
                with tempfile.NamedTemporaryFile(mode="w", dir=self.cache, delete=False, encoding="utf-8") as f:
                    json.dump(record, f, ensure_ascii=False, allow_nan=False)
                Path(f.name).replace(cached)
            record["sha256"] = key
            for frame in record["frames"]:
                frame["vector"] = self.np.asarray(frame["vector"], dtype=self.np.float32)
            self.loaded[path] = record
            self.stats["assets"] += 1
        return self.loaded[path]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parents[1]/"dataset")
    parser.add_argument("--fetch", action="store_true", help="Fetch and verify pinned CLIP weights")
    parser.add_argument("--index", action="store_true", help="Inspect all supplied local images and videos")
    args = parser.parse_args()
    if args.fetch:
        check_models(DEFAULT_HOME, fetch=True)
    if args.index:
        index = MediaIndex()
        assets = sorted(p for p in (args.dataset/"media").rglob("*") if p.suffix.lower() in (".mp4",".jpg"))
        if not assets:
            parser.error("No assets found")
        for i,path in enumerate(assets, 1):
            data = index.read(path)
            print(i, path.name, len(data["frames"]), flush=True)
        print(index.stats)
