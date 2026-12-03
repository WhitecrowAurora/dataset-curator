"""中心缓存小型分片画师表；下载发生在调度事务之外。"""
import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

from source_catalog.network import open_url
from . import store as settings

LOCK = threading.Lock()


def token(store):
    from server import read_hf_token_for
    return read_hf_token_for(store)


def pin(store, repo, cfg):
    if cfg['enabled'] and not cfg['revision']:
        with open_url('https://huggingface.co/api/datasets/' + quote(repo, safe='/') + '/revision/main', token(store)) as r:
            cfg['revision'] = json.load(r)['sha']
    return settings.validate(cfg)


def stem(package):
    name = package.replace('\\', '/').rsplit('/', 1)[-1]
    for suffix in ('.tar.gz', '.tar', '.tgz', '.zip'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    raise ValueError('画师表需要对应 tar 或 zip 分片')


def _index(parquet, folder, sha):
    # 下次使用同一版表时只读磁盘索引。短进程退出后释放 Arrow 的原生内存。
    index = folder / (sha + '.artists-v1.json.gz')
    if not index.is_file():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            temp = Path(handle.name)
        try:
            script = Path(__file__).with_name('parquet_index.py')
            result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(script), str(parquet), str(temp)],
                                    stderr=subprocess.PIPE, encoding='utf-8', errors='replace')
            if result.returncode:
                raise ValueError(result.stderr.strip() or '画师表解码进程异常退出')
            temp.replace(index)
        finally:
            temp.unlink(missing_ok=True)
    return index


def table_file(store, repo, package, cfg, *, cached=False):
    name = stem(package)
    relative = cfg['directory'] + '/' + name + '.artist.parquet'
    key = hashlib.sha256((repo + '\n' + cfg['revision'] + '\n' + relative).encode()).hexdigest()
    folder = Path(store.dir) / 'artist-tables'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (key + '.parquet')
    with LOCK:
        if path.is_file():
            with path.open('rb') as source:
                digest = hashlib.sha256()
                for block in iter(lambda: source.read(131072), b''):
                    digest.update(block)
                sha = digest.hexdigest()
            return _index(path, folder, sha), sha
        if cached:
            return None
        url = ('https://huggingface.co/datasets/' + quote(repo, safe='/') + '/resolve/'
               + cfg['revision'] + '/' + quote(relative, safe='/'))
        with open_url(url, token(store)) as source:
            data = source.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ValueError('单分片画师表过大，请检查目录')
        sha = hashlib.sha256(data).hexdigest()
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
            temp = Path(handle.name)
        try:
            temp.write_bytes(data)
            del data
            try:
                index = _index(temp, folder, sha)
            except ValueError:
                temp.replace(path.with_suffix('.invalid'))
                raise
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return index, sha


def load_table(files, repo, package, cfg):
    path, sha = files
    with gzip.open(path, 'rt', encoding='utf8') as source:
        mark, names, mapping = json.load(source)
    if mark and stem(mark) != stem(package):
        raise ValueError('画师表分片标记与任务不一致')
    for key, index in mapping.items():
        mapping[key] = names[index]
    return dict(mapping=mapping, shard=package, rows=len(mapping), source=settings.spec(repo, cfg), sha256=sha)


def prepare(store, repo, package, cfg=None, *, cached=False):
    if cfg is None:
        c = store.conn()
        try:
            cfg = settings.config(c, repo)
        finally:
            c.close()
    if not cfg['enabled']:
        return None
    files = table_file(store, repo, package, cfg, cached=cached)
    return load_table(files, repo, package, cfg) if files else None


def for_task(store, task, *, cached=False):
    from urllib.parse import urlsplit, parse_qs
    options = json.loads(task.get('annotation_json') or '{}')
    uri = options.get('artist_table')
    if not uri:
        raise ValueError('任务没有画师表配置')
    parsed = urlsplit(uri)
    path = parsed.path.strip('/').split('/')
    if parsed.scheme != 'hf' or parsed.netloc != 'datasets' or len(path) < 3 or '/'.join(path[:2]) != task['repo']:
        raise ValueError('画师表来源与任务仓库不一致')
    cfg = settings.validate(dict(enabled=True, directory='/'.join(path[2:]), revision=parse_qs(parsed.query)['revision'][0]))
    return prepare(store, task['repo'], task['pkg'], cfg, cached=cached)
