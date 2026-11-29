"""仓库展示统计；文件签名只用于复用引用计数，GC 始终读取实时引用。"""
import stat
import threading


class BlobStats:
    def __init__(self):
        self._lock = threading.Lock()
        self._signature = None
        self._referenced = 0

    @staticmethod
    def _files(root):
        for path in root.rglob('*'):
            try:
                info = path.stat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield path, info

    def snapshot(self, store):
        with self._lock:
            chunks = total = finished = 0
            for _, info in self._files(store.objects):
                chunks += 1
                total += info.st_size
            references = []
            for path, info in self._files(store.files):
                if not path.name.endswith(('.chunks', '.part', '.verify.json')):
                    finished += 1
                # rglob('*.chunks') follows the platform's case matching rules.
                if path.match('*.chunks'):
                    references.append((path, info))
            signature = tuple(sorted((str(path), info.st_dev, info.st_ino,
                                      info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                                     for path, info in references))
            if signature != self._signature:
                used = set()
                complete = True
                for path, _ in references:
                    try:
                        used.update(line.strip() for line in
                                    path.read_text(encoding='utf-8').splitlines() if line.strip())
                    except OSError:
                        complete = False
                self._referenced = len(used)
                self._signature = signature if complete else None
            return {'chunks': chunks, 'bytes': total, 'files': finished,
                    'root': str(store.root), 'referenced': self._referenced}
