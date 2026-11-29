"""复用 TAR 成员索引，保留 tarfile 的重名、目录和链接读取规则。"""
from __future__ import annotations

import tarfile


class IndexedTarFile(tarfile.TarFile):
    """读归档时惰性建立名称索引；成员顺序与原归档保持一致。"""

    def getmember(self, name):
        self._check()
        index = getattr(self, "_name_index", None)
        if index is None:
            # tarfile 对重名成员取最后一个；字典覆盖遵循同样的规则。
            index = self._name_index = {member.name: member for member in self.getmembers()}
        member = index.get(name.rstrip("/"))
        if member is None:
            return super().getmember(name)
        return member
