"""分片之间交还执行权，保留后续租约供模型卸载后续接。"""
import os


EXIT_RELOAD = 75


def recycle(leases, held):
    if not leases or os.environ.get('FOXLABEL_RECYCLE_MODELS') != '1':
        return False
    held[:] = leases
    return True
