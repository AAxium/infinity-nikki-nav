"""追寻平地路段。只走已复核的折线，视角、位置与终点地标分别验证。"""
import hashlib
import math
from pathlib import Path

from core.app import AppRuntimeConfig, build_region_vision
from core.contracts import ConfidenceLevel, FramePacket, RecoveryState, WorldCoord
from core.mapping.region import RegionRegistry, map_fingerprint
from core.movement.pid import (
    HeadingPIDController, PIDConfig, bearing_to_target_deg, shortest_angular_error_deg,
)

MAPS = Path(__file__).resolve().parents[1] / 'maps'


def number(value, low, high, label):
    if type(value) not in (float, int) or not low <= value <= high:
        raise ValueError(f'{label} 需要在 {low} 到 {high} 之间')
    return float(value)


def distance_to_leg(point, a, b):
    x, y = point
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = ((x - a[0]) * dx + (y - a[1]) * dy) / max(dx * dx + dy * dy, 1e-12)
    t = max(0., min(1., t))
    return math.hypot(x - a[0] - dx*t, y - a[1] - dy*t)


class RouteVision:
    """与 F3 一致的区域、底图和坐标变换。每次换段重新定位。"""

    def __init__(self, region, maps=MAPS):
        if not isinstance(region, str) or not region or Path(region).name != region or region in ('.', '..'):
            raise ValueError('需要 maps 下的单个区域名')
        directory = maps / region
        manifest = directory / '_manifest.json'
        descriptor = RegionRegistry.from_region_manifest(manifest, region_id=region)
        image = directory / '_map-frame.png'
        if not descriptor.calibrated or Path(descriptor.base_map_path).resolve() != image.resolve():
            raise ValueError('需要已标定的独立区域底图 _map-frame.png')
        self.pipeline = build_region_vision(descriptor, AppRuntimeConfig(maps_root=maps))
        self.bounds = descriptor.bounds
        self.region = region
        self.signature = hashlib.sha256(manifest.read_bytes() + map_fingerprint(image).encode()).hexdigest()
        self.index = 0

    def reset(self):
        self.pipeline.reset()

    def read(self, frame, ts):
        self.index += 1
        if frame.shape[:2] != (540, 960):
            raise ValueError('追寻定位需要 960×540 标准画面')
        result = self.pipeline.process_frame(FramePacket(
            self.index, ts, frame, frame, (960, 540), (0, 0, 960, 540), True,
        ))
        if result.decision.recovery_state == RecoveryState.CRITICAL_LOST:
            # 只有锁存失效才重置，低置信帧仍可参与下一帧的跟踪。
            self.reset()
            return None
        pose = result.pose
        coord = pose.coord
        if (result.decision.should_halt_movement or not result.decision.is_pose_trusted
                or pose.confidence_level not in (ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM)
                or coord is None or coord.region_id != self.region or not self.bounds.contains(coord)
                or pose.heading_deg is None or not math.isfinite(pose.heading_deg)
                or result.heading is None or not result.heading.heading_confidence >= .55):
            return None
        return float(coord.x), float(coord.y), float(pose.heading_deg)


class GroundGuide:
    def __init__(self, spec):
        self.vision = RouteVision(spec['region'])
        if spec['signature'] != self.vision.signature:
            raise ValueError('底图或坐标变换已变化，请复核录制路线')
        self.scale = number(spec['pixels_per_degree'], .1, 100, '每度鼠标偏移')
        self.radius = number(spec['radius'], .1, 8, '到达半径')

    def validate(self, points):
        if not isinstance(points, list) or not 2 <= len(points) <= 512:
            raise ValueError('平地导航需要 2 到 512 个坐标，首点为起点')
        for p in points:
            if (not isinstance(p, list) or len(p) != 2
                    or any(type(v) not in (float, int) or not math.isfinite(v) for v in p)
                    or not self.vision.bounds.contains(WorldCoord(self.vision.region, *p))):
                raise ValueError(f'坐标无效或超出底图 {p}')
        if any(math.dist(a, b) <= self.radius for a, b in zip(points, points[1:])):
            raise ValueError('相邻点距离太近，请合并点位或减小半径')

    def walk(self, points, device, log):
        self.vision.reset()
        pid = HeadingPIDController(PIDConfig(max_steer_dx=72, pixels_per_deg=self.scale,
                                             max_slew_rate_deg_per_step=10))
        moving = False
        try:
            for index, goal in enumerate(points):
                pid.reset()
                entered = last = device.now()
                hits, turns = 0, 0
                best, improved = math.inf, entered
                while device.now() < entered + (10 if index else 3):
                    frame = device.frame()
                    now = device.now()
                    pose = self.vision.read(frame, now)
                    if pose is None:
                        device.release()
                        if index or moving:
                            raise ValueError('定位或朝向不可信，已松键')
                        hits = 0
                        device.pause()
                        continue
                    if device.now() - now > .2 or (moving and now - last > .35):
                        raise ValueError('定位画面已过期')
                    xy, heading = pose[:2], pose[2]
                    dist = math.dist(xy, goal)
                    dt, last = max(.01, now - last), now
                    if index and distance_to_leg(xy, points[index-1], goal) > 2 * self.radius:
                        raise ValueError('偏离已验证平地路线')
                    if dist <= self.radius:
                        if moving:
                            device.release()
                            moving = False
                        hits += 1
                        if hits == 2:
                            log(f'平地定位 {index+1}/{len(points)}')
                            break
                    elif not index:
                        raise ValueError('实际位置与录制起点不符')
                    else:
                        hits = 0
                        if best - dist > self.radius / 4:
                            best, improved = dist, now
                        if now - improved > 3:
                            raise TimeoutError('平地连续 3 秒未接近目标')
                        target = bearing_to_target_deg(*xy, *goal)
                        error = shortest_angular_error_deg(target, heading)
                        if abs(error) > 8:
                            if moving:
                                device.release()
                                moving = False
                            turns += 1
                            if turns > 24:
                                raise TimeoutError('转向未收敛')
                            correction = pid.update(target, heading, dt)
                            # 角度左正，实机鼠标右正。微分瞬间反向时先等下一帧。
                            if correction * error > 0:
                                dx = -math.copysign(max(1, min(72, round(abs(correction)*self.scale))), error)
                                device.send({'action': 'turn', 'dx': int(dx)})
                        elif not moving:
                            device.send({'action': 'move', 'direction': 'W'})
                            moving = True
                    device.pause()
                else:
                    raise TimeoutError('平地定位或移动超时')
        finally:
            device.release()
