"""`data/good/<模特ID>/<三位序号>/` 目录规则的**唯一实现**。

这条规则决定 20 万个文件物理上落在哪个文件夹，之前有三份各自演化的副本：
  - `main.py` 的 `ImageClassifierApp._resolve_good_subfolder`（批量导入走它）
  - `main.py:open_video_processor` 里内联手抄的一份（视频预览面板保存走它）
  - `backend/server.py` 的 `_resolve_model_subfolder`（Web 端批量改模特走它）
三份已经漂移：内联那份只统计 VIDEO_EXTENSIONS，另外两份统计 VIDEO|AUDIO，
于是同一个文件夹里只要有 .mp3/.m4a，"该不该滚动到下一个序号"就会得出不同答案。

规则本身很简单，集中在这里之后两个入口不可能再分叉。
"""
import os

from .media_detector import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    MEDIA_KIND_AUDIO,
    MEDIA_KIND_UNKNOWN,
    MEDIA_KIND_VIDEO,
    VIDEO_EXTENSIONS,
)

# 图片每子文件夹 1000 个；视频/音频 500 个。超过就滚动到下一个三位序号文件夹。
SUBFOLDER_LIMIT_IMAGE = 1000
SUBFOLDER_LIMIT_AV = 500


def is_av_domain(media_kind=None, ext_l='', video_extensions=VIDEO_EXTENSIONS,
                 audio_extensions=AUDIO_EXTENSIONS):
    """判断一个文件是否按"视频/音频"口径计数。

    媒体类型未知时回退扩展名判断 —— 此时扩展名是唯一还剩的信号，
    否则一个没被识别出来的 .mp4 会被按图片口径(1000)计数。
    """
    if media_kind in (MEDIA_KIND_VIDEO, MEDIA_KIND_AUDIO):
        return True
    if media_kind is None or media_kind == MEDIA_KIND_UNKNOWN or media_kind == '':
        return (ext_l or '').lower() in (set(video_extensions) | set(audio_extensions))
    return False


def count_media_in_folder(folder, allowed_extensions):
    """统计文件夹内扩展名属于 allowed_extensions 的文件数（不递归，忽略子目录）。"""
    allowed = set(allowed_extensions)
    try:
        return sum(
            1 for name in os.listdir(folder)
            if os.path.isfile(os.path.join(folder, name))
            and os.path.splitext(name)[1].lower() in allowed
        )
    except OSError:
        return 0


def resolve_good_subfolder(data_root, model_id, media_kind=None, ext_l='',
                           image_extensions=IMAGE_EXTENSIONS,
                           video_extensions=VIDEO_EXTENSIONS,
                           audio_extensions=AUDIO_EXTENSIONS):
    """返回（并按需创建）`<data_root>/good/<model_id>/<NNN>/` 目标文件夹。

    未满则继续用最后一个序号文件夹，满了则滚动到下一个三位序号（001、002…）。
    目录不存在或不可读时按 0 计数，宁可复用也不跳过序号。
    """
    base_folder = os.path.join(data_root, 'good', str(model_id))
    os.makedirs(base_folder, exist_ok=True)

    if is_av_domain(media_kind, ext_l, video_extensions, audio_extensions):
        limit = SUBFOLDER_LIMIT_AV
        allowed = set(video_extensions) | set(audio_extensions)
    else:
        limit = SUBFOLDER_LIMIT_IMAGE
        # 图片口径的计数含视频（历史行为，勿改成纯 IMAGE_EXTENSIONS，否则老文件夹会突然"没满"）
        allowed = set(image_extensions) | set(video_extensions)

    try:
        subs = [n for n in os.listdir(base_folder)
                if os.path.isdir(os.path.join(base_folder, n)) and n.isdigit()]
    except OSError:
        subs = []

    if not subs:
        sub_name = '001'
    else:
        last = sorted(subs)[-1]
        if count_media_in_folder(os.path.join(base_folder, last), allowed) >= limit:
            sub_name = f'{int(last) + 1:03d}'
        else:
            sub_name = last

    target_folder = os.path.join(base_folder, sub_name)
    os.makedirs(target_folder, exist_ok=True)
    return target_folder
