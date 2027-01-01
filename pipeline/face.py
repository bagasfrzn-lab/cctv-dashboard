#!/usr/bin/env python3
"""SCRFD-500m face detection + ArcFace (w600k_mbf) embedding + capture quality score.

Models: buffalo_sc pack (insightface releases) -> ../models/det_500m.onnx, w600k_mbf.onnx
Runs on onnxruntime CPU (dell i3: det ~30 ms @640, emb ~25 ms @112).
Coordinates returned are always in FULL-FRAME PIXELS of the image passed in.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
import onnxruntime as ort

STRIDES = (8, 16, 32)
NUM_ANCHORS = 2
TEMPLATE_112 = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
     [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)

# Thresholds, in MAIN-FRAME pixels (2304-wide stream). Measured on this camera/model:
# a 42 px face still embeds at cosine 0.89 to the same person (0.04 to others), so 40 px
# is the floor for recognition; 90 px scores full size points and stops the window early.
MIN_FACE_PX_MAIN = 40.0     # face height needed for a usable embedding (px in the 2304-wide frame)
GREAT_FACE_PX_MAIN = 90.0   # face height that scores full size points


def _anchor_centers(stride, h, w):
    centers = np.stack(np.mgrid[:h, :w][::-1], axis=-1).astype(np.float32)  # x,y per cell
    centers = (centers * stride).reshape((-1, 2))
    centers = np.stack([centers] * NUM_ANCHORS, axis=1).reshape((-1, 2))
    return centers


def _distance2bbox(points, distance):
    x1 = points[:, 0] - distance[:, 0]
    y1 = points[:, 1] - distance[:, 1]
    x2 = points[:, 0] + distance[:, 2]
    y2 = points[:, 1] + distance[:, 3]
    return np.stack([x1, y1, x2, y2], axis=-1)


def _nms(dets, thresh=0.4):
    if len(dets) == 0:
        return []
    x1, y1, x2, y2, sc = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = sc.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        ovr = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


class FaceEngine:
    def __init__(self, det_path: str, emb_path: str, threads: int = 2):
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.log_severity_level = 3  # silences the fixed-shape "VerifyOutputSizes" warnings
        self.det = ort.InferenceSession(det_path, so, providers=["CPUExecutionProvider"])
        self.emb = ort.InferenceSession(emb_path, so, providers=["CPUExecutionProvider"])
        self.det_in = self.det.get_inputs()[0].name
        self.emb_in = self.emb.get_inputs()[0].name

    # ------------------------------------------------------------------ det
    def detect(self, frame_bgr, region=None, max_side: int = 1024, conf: float = 0.5):
        """Detect faces. region=(x0,y0,x1,y1) full-frame px crop to search or None.

        Returns list of {"score", "box": [x1,y1,x2,y2] px, "kps": (5,2) px, "px_h"}.
        """
        h, w = frame_bgr.shape[:2]
        if region is None:
            rx0, ry0, rx1, ry1 = 0, 0, w, h
        else:
            rx0, ry0, rx1, ry1 = (max(0, int(region[0])), max(0, int(region[1])),
                                  min(w, int(region[2])), min(h, int(region[3])))
        crop = frame_bgr[ry0:ry1, rx0:rx1]
        ch, cw = crop.shape[:2]
        if ch < 32 or cw < 32:
            return []
        scale = min(1.0, max_side / max(cw, ch))
        nw, nh = max(32, int(round(cw * scale))), max(32, int(round(ch * scale)))
        pw, ph = int(math.ceil(nw / 32.0) * 32), int(math.ceil(nh / 32.0) * 32)
        canvas = np.zeros((ph, pw, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)
        blob = (canvas.astype(np.float32) - 127.5) / 128.0
        blob = np.ascontiguousarray(blob[:, :, ::-1].transpose(2, 0, 1)[None])
        outs = self.det.run(None, {self.det_in: blob})
        sxf, syf = nw / float(cw), nh / float(ch)

        dets, kpss = [], []
        for i, s in enumerate(STRIDES):
            scores = outs[i].reshape(-1)
            bbox = outs[i + 3].reshape(-1, 4)
            kps = outs[i + 6].reshape(-1, 10)
            centers = _anchor_centers(s, ph // s, pw // s)
            idx = np.where(scores >= conf)[0]
            if idx.size == 0:
                continue
            b = _distance2bbox(centers[idx], bbox[idx] * s)
            k = centers[idx][:, None, :] + (kps[idx] * s).reshape(-1, 5, 2)
            sc = scores[idx]
            dets.append(np.concatenate([b, sc[:, None]], axis=1))
            kpss.append(k)
        if not dets:
            return []
        dets = np.concatenate(dets, axis=0)
        kpss = np.concatenate(kpss, axis=0)
        keep = _nms(dets)
        out = []
        for i in keep:
            x1, y1, x2, y2, sc = dets[i]
            k = kpss[i].copy()
            # canvas -> crop -> full frame
            k[:, 0] = rx0 + k[:, 0] / sxf
            k[:, 1] = ry0 + k[:, 1] / syf
            box = [float(rx0 + x1 / sxf), float(ry0 + y1 / syf),
                   float(rx0 + x2 / sxf), float(ry0 + y2 / syf)]
            out.append({"score": float(sc), "box": [round(v, 1) for v in box],
                        "kps": k, "px_h": round(box[3] - box[1], 1)})
        out.sort(key=lambda d: (d["box"][2] - d["box"][0]) * (d["box"][3] - d["box"][1]), reverse=True)
        return out

    # ----------------------------------------------------------------- emb
    @staticmethod
    def align(frame_bgr, kps):
        M, _ = cv2.estimateAffinePartial2D(np.asarray(kps, dtype=np.float32), TEMPLATE_112,
                                           method=cv2.LMEDS)
        if M is None:
            return None
        return cv2.warpAffine(frame_bgr, M, (112, 112), borderValue=(0, 0, 0))

    def embed(self, aligned_bgr):
        x = aligned_bgr[:, :, ::-1].astype(np.float32)  # BGR -> RGB, insightface convention
        x = (x - 127.5) / 127.5
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        e = self.emb.run(None, {self.emb_in: x})[0][0].astype(np.float32)
        return e / (np.linalg.norm(e) + 1e-9)

    def embed_face(self, frame_bgr, det):
        """Return (embedding, aligned_bgr) for a detection."""
        aligned = self.align(frame_bgr, det["kps"])
        if aligned is None:
            return None, None
        return self.embed(aligned), aligned

    # ------------------------------------------------------------- quality
    @staticmethod
    def frontal_score(kps) -> float:
        le, re, nose, ml, mr = kps[:5]
        eye_mid = (le + re) / 2.0
        eye_d = float(np.linalg.norm(re - le)) + 1e-6
        yaw = abs(float(nose[0]) - float(eye_mid[0])) / eye_d
        mouth_mid = (ml + mr) / 2.0
        mouth_d = float(mouth_mid[1] - eye_mid[1])
        pitch = abs((float(nose[1]) - float(eye_mid[1])) / (mouth_d if abs(mouth_d) > 1e-3 else 1e-3) - 0.55)
        f = 1.0 - (yaw / 0.35) * 0.7 - (pitch / 0.45) * 0.3
        return float(np.clip(f, 0.0, 1.0))

    def quality(self, frame_bgr, det, aligned=None) -> dict:
        ref = frame_bgr.shape[1] / 1280.0 or 1.0
        px_h_main = float(det["px_h"])
        px_h_1280 = px_h_main / ref
        size = float(np.clip(px_h_main / GREAT_FACE_PX_MAIN, 0.0, 1.0))
        frontal = self.frontal_score(det["kps"])
        if aligned is None:
            aligned = self.align(frame_bgr, det["kps"])
        if aligned is None:
            sharp, bright = 0.0, 0.5
        else:
            g = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
            lap = cv2.Laplacian(g, cv2.CV_64F).var()
            sharp = float(np.clip(lap / 140.0, 0.0, 1.0))
            m = float(g.mean())
            bright = 1.0 - max(0.0, (45.0 - m) / 45.0, (m - 210.0) / 45.0)
            bright = float(np.clip(bright, 0.0, 1.0))
        conf = float(np.clip(det["score"], 0.0, 1.0))
        raw = 0.40 * size + 0.25 * frontal + 0.20 * sharp + 0.15 * conf
        score = round(raw * (0.5 + 0.5 * bright), 4)
        # "usable" = good enough AND not a back/profile view. Calibrated on real passes:
        # back-of-head 0.0 (16:40), 3/4 view mid-turn 0.30 (16:46), straight-on ~0.9.
        usable = bool(px_h_main >= MIN_FACE_PX_MAIN and det["score"] >= 0.5 and frontal >= 0.20)
        great = bool(px_h_main >= GREAT_FACE_PX_MAIN and frontal >= 0.8 and sharp >= 0.6 and conf >= 0.85)
        return {"score": score, "px_h": round(px_h_main, 1), "px_h_1280": round(px_h_1280, 1),
                "frontal": round(frontal, 3), "sharp": round(sharp, 3), "conf": round(conf, 3),
                "bright": round(bright, 3), "usable": usable, "great": great}


def match_ranked(emb, gallery):
    """gallery: list of (face_id, person_id, name, category, embedding np.float32).
    Returns [(row, sim), ...] one entry per person, best cosine first."""
    per_person = {}
    for row in gallery:
        sim = float(np.dot(emb, row[4]))
        pid = row[1]
        if pid not in per_person or sim > per_person[pid][1]:
            per_person[pid] = (row, sim)
    return sorted(per_person.values(), key=lambda x: x[1], reverse=True)


def match(emb, gallery, threshold=0.50, low_threshold=0.42, margin=0.12):
    """Backward-compatible accept/reject wrapper around match_ranked()."""
    ranked = match_ranked(emb, gallery)
    if not ranked:
        return None, -1.0
    best, best_sim = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    if best_sim >= threshold:
        return best, best_sim
    if best_sim >= low_threshold and (best_sim - second) >= margin:
        return best, best_sim
    return None, best_sim
