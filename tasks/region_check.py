"""从大世界打开一次地图留存区域核验依据，退出回到大世界。"""
from tasks.daily import DailyTask
from tasks.navigator import Navigator, MAP


class Task(DailyTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '导航区域核验'
        self.description = '仅查看地图并返回，不选择传送点。'

    def reset_to_start(self):
        self.focus()
        if self.read('^地图$', **MAP):
            Navigator(self).close_map()

    def run(self):
        nav = Navigator(self)
        self.focus()
        if not self.world_visible():
            raise RuntimeError('未确认大世界')
        self.key('m', wait=1.2)
        try:
            self.await_text('^地图$', timeout=4, **MAP)
            self.evidence('region_check')
        finally:
            if self.read('^地图$', **MAP):
                nav.close_map()
        if not self.world_visible():
            raise RuntimeError('地图核验后未确认返回大世界')
        return {'returned_to_world': True}
