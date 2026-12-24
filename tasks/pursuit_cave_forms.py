"""洞窟录制的形态记录。仅存分类和已遮挡画面的校验值，不存实机 HUD 裁片。"""
import hashlib
import json
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

from tasks.pursuit_cave_hud import FORM_REFS, read_forms
from tasks.pursuit_replay import reference_canvas


TEMPLATES = Path('cache/pursuit-local/cave-forms.npz')
SIDECAR = 'cave-forms.json'


def icon_image(image):
    return reference_canvas(image)[394:467, 690:809, 1].copy()


def check_icons(icons):
    if read_forms(icons, icons[[0, -1]]) != ['small', 'normal']:
        raise ValueError('形态参考图冲突，无法区分变小和原身')


def load_icons(path=TEMPLATES):
    try:
        with np.load(path, allow_pickle=False) as data:
            icons = data['icons']
            if not np.array_equal(data['frames'], FORM_REFS):
                raise ValueError('形态模板版本不符')
            check_icons(icons)
            return icons
    except (EOFError, BadZipFile, KeyError, TypeError, IndexError) as exc:
        raise ValueError('洞窟形态模板损坏') from exc


def save_icons(path, icons):
    check_icons(icons)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open('xb') as out:
        np.savez_compressed(out, frames=FORM_REFS, icons=icons)


def masked_digest(frame):
    if frame.shape != (540, 960, 3) or frame.dtype != np.uint8 or frame[475:].any():
        raise ValueError('洞窟录制帧未按标准尺寸遮挡底部')
    return hashlib.sha256(np.ascontiguousarray(frame)).hexdigest()


def metadata(icons, rows):
    return dict(version=1, templates=hashlib.sha256(np.ascontiguousarray(icons)).hexdigest(), samples=rows)


def load_rows(directory, icons, times):
    path = directory / SIDECAR
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf8'))
    if (not isinstance(data, dict) or data.get('version') != 1
            or data.get('templates') != metadata(icons, [])['templates']
            or not isinstance(data.get('samples'), list) or len(data['samples']) != len(times)):
        raise ValueError('形态记录版本、模板或帧数不匹配')
    for index, (row, ts) in enumerate(zip(data['samples'], times)):
        if (not isinstance(row, dict) or row.get('file') != f'{index:05d}.png'
                or row.get('seconds') != ts or 'form' not in row or row['form'] not in (None, 'small', 'normal')
                or not isinstance(row.get('digest'), str)):
            raise ValueError(f'第 {index} 帧的形态记录与录制目录不匹配')
    return data['samples']
