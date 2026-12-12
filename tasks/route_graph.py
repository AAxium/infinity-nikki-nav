"""通过已标定地标定位，按有向边规划和核验跨层移动。"""

import heapq
import math

from tasks.visual_flow import compile_steps, execute


class RouteGraph:
    def __init__(self, spec, markers, bindings, *, equipment=None):
        self.nodes = spec['nodes']
        self.goal = spec['goal']
        self.edges = {key: [] for key in self.nodes}
        if not math.isfinite(spec['max_jump']) or spec['max_jump'] < 0:
            raise ValueError('无效的跳跃高度')
        if self.goal not in self.nodes or not spec['edges']:
            raise ValueError('路线缺少终点或边')
        self.locations = {}
        for key, point in self.nodes.items():
            marker = point['marker']
            if marker in self.locations or marker not in markers.regions:
                raise ValueError(f'地标缺失或重复 {marker}')
            self.locations[marker] = key
            if len(point['xyz']) != 3 or not all(math.isfinite(v) for v in point['xyz']):
                raise ValueError('无效三维坐标')
            if type(point['floor']) is not int:
                raise ValueError('缺少楼层')
        for edge in spec['edges']:
            src, dest = edge['from'], edge['to']
            a, b = self.nodes[src], self.nodes[dest]
            dz = b['xyz'][2] - a['xyz'][2]
            kind = edge['kind']
            if kind not in ('walk', 'jump', 'glide', 'drop', 'lift', 'stairs', 'zipline'):
                raise ValueError('未知通行方式')
            if kind == 'walk' and (dz or a['floor'] != b['floor']):
                raise ValueError('平移不允许跨层')
            if (kind == 'jump' and dz > spec['max_jump']) or (kind == 'drop' and dz >= 0):
                raise ValueError('高度差不允许通行')
            steps = compile_steps(edge['steps'], markers, bindings, equipment=equipment)
            if not steps or a['marker'] not in steps[0]['before'] or b['marker'] not in steps[-1]['after']:
                raise ValueError('路段缺少起点或落点证据')
            if kind in ('jump', 'glide') and not any(s['action'] == kind for s in steps):
                raise ValueError('路段缺少对应动作')
            cost = edge.get('cost', max(1, math.dist(a['xyz'], b['xyz'])))
            if not math.isfinite(cost) or cost <= 0:
                raise ValueError('代价无效')
            self.edges[src].append((dest, cost, steps))

    def path(self, start, blocked=()):
        queue = [(0, start, ())]
        visited = set()
        while queue:
            cost, node, path = heapq.heappop(queue)
            if node in visited:
                continue
            visited.add(node)
            if node == self.goal:
                return path
            for i, (dest, weight, _) in enumerate(self.edges[node]):
                if (node, i) not in blocked:
                    heapq.heappush(queue, (cost + weight, dest, path + ((node, i),)))
        raise ValueError(f'{start} 没有可达终点的路径')

    def travel(self, markers, device, log, stable):
        blocked = set()
        failures = 0
        # 从当前真实地标续跑，不重放上一次输入。偏航后只从能确认的地标重算。
        for _ in range(2 * len(self.nodes) + 4):
            here, _ = stable(device, lambda f: markers.read(f, self.locations, pending=True), '当前位置')
            log(f'定位 {here} · 楼层 {self.nodes[here]["floor"]}')
            if here == self.goal:
                return
            src, i = self.path(here, blocked)[0]
            dest, _, steps = self.edges[src][i]
            try:
                execute(steps, markers, device, log)
            except TimeoutError:
                failures += 1
                if failures > 2 or any(s['action'] not in ('move', 'jump', 'wait') for s in steps):
                    raise
                blocked.add((src, i))
                log(f'{src} → {dest} 未确认到达，重新定位并绕行')
        raise ValueError('超过重定位上限')
