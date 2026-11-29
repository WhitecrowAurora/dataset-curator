"""把中心画师前缀争议返回为逐图明细，不提交有争议的归并。"""


def report(table, issues):
    reviews = list({(r['image_id'], r['part']): r for r in issues}.values())
    ids = list(dict.fromkeys(r['image_id'] for r in reviews))
    return dict(source=table['source'], origin='center', changed_tag=0, changed_nl=0,
                review_count=len(reviews), image_count=len(ids), image_ids=ids,
                image_ids_by_part={p: [r['image_id'] for r in reviews if r['part'] == p]
                                   for p in ('tag', 'nl')}, review_samples=reviews[:100])


def current_issues(previous, review):
    """只更新本次核对的侧，避免 NL 的修正清掉 TAG 的待处理记录。"""
    saved = previous.get('artist_issues')
    if saved is None:
        old = previous.get('artist_reinject') or {}
        saved = old.get('image_ids_by_part') or {p: old.get('image_ids', []) for p in ('tag', 'nl')}
    result = {p: list(saved.get(p, [])) for p in ('tag', 'nl')}
    for part in review.get('parts', []):
        result[part] = review['image_ids_by_part'][part]
    return result


class ReviewRequired(ValueError):
    def __init__(self, table, issues):
        value = report(table, issues)
        self.report = {'artist_reinject': value}
        super().__init__(f"中心发现 {value['image_count']} 张图片的旧画师前缀需核对，尚未完成登记；"
                         '请核对明细后使用强制重新注入，无需启动模型')


def require_review(table, issues):
    if issues:
        raise ReviewRequired(table, issues)
