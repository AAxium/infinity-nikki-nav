"""生成本地 1080p 模板与数量冲突样例。"""

import json
import sys
from pathlib import Path

import cv2
import numpy as np


def make(folder):
    folder.mkdir(parents=True, exist_ok=False)
    markers = {}
    for filename, count in [("reference.png", 4), ("changed.png", 9)]:
        frame = np.full((1080, 1920, 3), (57, 31, 50), np.uint8)
        cv2.circle(frame, (1760, 50), 420, (90, 45, 105), -1)
        cv2.circle(frame, (120, 1080), 330, (99, 44, 131), -1)
        cv2.putText(
            frame,
            "WISH  /  REVIEW",
            (145, 236),
            0,
            2.8,
            (210, 195, 255),
            6,
            cv2.LINE_AA,
        )
        cv2.putText(
            frame,
            "OFFLINE     +     01",
            (148, 315),
            0,
            1.1,
            (167, 133, 218),
            2,
            cv2.LINE_AA,
        )
        for i, (key, label, n) in enumerate(
            [
                ("balance/87", "ENERGY", 87),
                ("count/4", "QUANTITY", count),
                ("cost/40", "COST", 40),
            ]
        ):
            x = 150 + i * 560
            cv2.rectangle(frame, (x, 435), (x + 510, 870), (87, 49, 88), -1)
            cv2.rectangle(frame, (x, 435), (x + 510, 446), (176, 106, 250), -1)
            cv2.putText(
                frame, label, (x + 48, 546), 0, 1.45, (213, 180, 250), 3, cv2.LINE_AA
            )
            cv2.putText(
                frame, str(n), (x + 60, 775), 0, 5, (255, 255, 255), 10, cv2.LINE_AA
            )
            markers[key] = ["reference.png", (x + 40) // 2, 310, 140, 100]
        cv2.imencode(".png", frame)[1].tofile(folder / filename)
    (folder / "markers.json").write_text(
        json.dumps({"simulation": True, "markers": markers}, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    make(Path(sys.argv[1]))
