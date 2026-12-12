"""星海地图坐标与箭头识别。"""
import cv2


# Offsets in the 960 x 540 map overview, relative to the 星海 map label.
# The destination card is verified before every teleport.
STATIONS = {'海滩': (225, 104), '主岛': (145, 2), '晶簇之谷': (-151, -208),
            '繁星之滨': (62, -181), '无界枢纽': (-283, 24)}


def player_arrow(frame):
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    cyan = cv2.inRange(hsv, (78, 30, 202), (102, 140, 255))
    _, _, shapes, centres = cv2.connectedComponentsWithStats(cyan)
    scale = width * height / (1920 * 1080)
    arrows = [(x * 960 / width, y * 540 / height)
              for (_, _, w, h, area), (x, y) in zip(shapes[1:], centres[1:])
              if 185 * scale < area < 395 * scale and .55 < w / h < 1.85
              and .17 * width < x < .83 * width and .18 * height < y < .82 * height]
    assert len(arrows) == 1, f'角色箭头候选数 {len(arrows)}'
    return arrows[0]
