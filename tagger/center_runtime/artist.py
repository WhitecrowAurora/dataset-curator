"""取得中心画师表并修正已有产物。"""
import hashlib
import io
import json
import shutil
import time
from pathlib import Path

from ..artist_reinject import rows, apply, id_of, payload, ArtistPrefixConflict, fit_caption
from .artifacts import request
from ..storage.atomic import write_json, write_bytes


def prepare(identity, task, output):
    from .annotation import options
    annotation = options(task.get('annotation'))
    if not annotation.get('artist_table'):
        return
    data = task.get('artist_data') or request(identity, task, 'artist', timeout=120)
    if data.get('source') != annotation['artist_table'] or data.get('shard') != task['package']:
        raise ValueError('中心画师表来源与派单不一致')
    if not isinstance(data.get('mapping'),dict) or any(not isinstance(v,list) or any(not isinstance(n,str) for n in v) for v in data['mapping'].values()):
        raise ValueError('中心画师表记录格式不正确')
    path = Path(output) / '.center-artist.json'
    write_json(path, data)
    task['artist_local_table'] = str(path)


def fit(text, prefix, value, tags=''):
    return fit_caption(text, prefix, value, tags)


def rewrite(files, expected, table, annotation, *, force, cancel):
    files = list(files)
    known = set(expected)
    converted = []
    stats = dict(changed_tag=0, changed_nl=0)
    issues = []
    from ..verification.local import rows as local_rows
    tags_by_id = {row['image_id']: row['tag']
                  for row in local_rows(list(map(Path, files)), expected) if row.get('tag')}
    if annotation.get('artist_inject_tags'):
        tags_by_id = {
            image_id: apply(tag, table['mapping'].get(id_of(image_id), []), 'tag',
                            source=table['source'], force=force)[0]
            for image_id, tag in tags_by_id.items()
        }

    def tags_for(image_id):
        value = payload(tags_by_id.get(image_id, ''))
        return value.get('tag', '') if isinstance(value, dict) else value or ''

    def convert(values):
        selected = [value for value in values if value.get('image_id') in known]
        updated, report = rows(selected, table, annotation, force=force, fit=fit,
                               tags_by_id=tags_by_id, issues=issues)
        for key in stats:
            stats[key] += report[key]
        iterator = iter(updated)
        return [next(iterator) if value.get('image_id') in known else value for value in values]

    for path in map(Path, files):
        if cancel.is_set():
            raise ValueError('画师补注入已取消')
        original = path.read_bytes()
        part = next((name for name in ('tag', 'nl') if path.stem.endswith('-' + name)
                     and not path.name.startswith('artifacts-')), None)

        def convert_file(values):
            if not part:
                return convert(values)
            result = []
            for value in values:
                bare = isinstance(value, dict) and (part not in value or
                        (part == 'tag' and isinstance(value.get('tag'), str)
                         and not isinstance(payload(value['tag']), dict)))
                if not bare:
                    result.extend(convert([value]))
                    continue
                image_id = value.get('image_id', path.stem[:-len('-' + part)])
                field = 'artist_inject_tags' if part == 'tag' else 'artist_inject'
                if image_id not in known or not annotation.get(field):
                    result.append(value)
                    continue
                names = table['mapping'].get(id_of(image_id), [])
                try:
                    updated, changed = apply(
                        value, names, part, source=table['source'], force=force, review=True,
                        fit=lambda text, prefix, data: fit(text, prefix, data, tags_for(image_id)))
                except ArtistPrefixConflict as exc:
                    issues.append(dict(image_id=image_id, part=part, artists=names,
                                       existing_prefix=exc.prefix, reason=str(exc)))
                    result.append(value)
                    continue
                stats['changed_' + part] += changed
                result.append(updated)
            return result

        if path.suffix == '.parquet':
            import pyarrow as pa
            import pyarrow.parquet as pq
            source = pq.read_table(io.BytesIO(original))
            before = source.to_pylist()
            after = convert(before)
            if before == after:
                continue
            buffer = io.BytesIO()
            pq.write_table(pa.Table.from_pylist(after, schema=source.schema), buffer)
            encoded = buffer.getvalue()
        elif path.suffix == '.jsonl':
            before = [json.loads(line) for line in original.decode('utf-8').splitlines() if line.strip()]
            after = convert_file(before)
            if before == after:
                continue
            encoded = ''.join(json.dumps(value, ensure_ascii=False) + '\n' for value in after).encode('utf-8')
        else:
            before = json.loads(original)
            if isinstance(before, list):
                after = convert_file(before)
            elif isinstance(before, dict) and isinstance(before.get('rows'), list):
                after = {**before, 'rows': convert(before['rows'])}
                if 'resolutions' in after:
                    decisions = []
                    for decision in after['resolutions']:
                        converted_row = convert([{'image_id': decision['image_id'],
                                                  decision['part']: decision.get('value', '')}])[0]
                        decisions.append({**decision, 'value': converted_row.get(decision['part'], '')})
                    after['resolutions'] = decisions
                if 'sha256' in after:
                    content = json.dumps(after['rows'], ensure_ascii=False, separators=(',', ':')).encode()
                    after['sha256'] = hashlib.sha256(content).hexdigest()
            else:
                after = convert_file([before])[0]
            if before == after:
                continue
            encoded = json.dumps(after, ensure_ascii=False).encode('utf-8')
        converted.append((path, original, encoded))

    stamp = str(time.time_ns())
    for path, original, encoded in converted:
        if cancel.is_set():
            raise ValueError('画师补注入已取消，已完成的修改保留')
        if path.read_bytes() != original:
            raise ValueError('补注入期间产物发生变化，请停止打标后重试')
        backup = path.parent / '.delete' / 'artist-reinject' / stamp / path.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        write_bytes(path, encoded)

    review = list({(value['image_id'], value['part']): value for value in issues}.values())
    ids = list(dict.fromkeys(value['image_id'] for value in review))
    return {**stats, 'source': table['source'], 'review_count': len(review),
            'image_count': len(ids), 'image_ids': ids,
            'review_parts': list(dict.fromkeys(value['part'] for value in review)),
            'review_samples': review[:100]}
