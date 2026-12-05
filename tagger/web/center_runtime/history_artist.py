"""历史产物画师表修正的核验结果。"""

from ...center_runtime.artist import rewrite


class ReviewRequired(ValueError):
    def __init__(self, stats, *, force=False):
        self.report = {'artist_reinject': stats}
        if force:
            message = f"有 {stats['review_count']} 条画师前缀无法识别，产物未回传，请检查相关记录格式"
        else:
            message = f"另有 {stats['review_count']} 条画师前缀需要人工核对，暂未回传"
        super().__init__(message)
