"""原立绘素材的独立渲染测试参数。桌面界面不加载这些素材。"""

from pathlib import Path

ART = Path(__file__).resolve().parents[1] / 'assets' / 'portraits'
# 各素材的名称、参考宽度和上沿偏移。
LOOKS = (('wishes', 478, -35), ('starlight', 482, -69), ('collect', 463, -6))
