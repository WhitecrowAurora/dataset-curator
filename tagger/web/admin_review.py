"""本地抽查界面的 MCP 适配，沿用本地 Web 服务入口。"""
from fastapi import APIRouter, HTTPException

from ..result_review import online

router = APIRouter(prefix='/api/admin-review')


def invoke(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/connect')
def connect(body: dict):
    return invoke(online.connect, body.get('url'), body.get('key'))


@router.post('/{sid}/disconnect')
def disconnect(sid: str):
    return online.disconnect(sid)


@router.post('/{sid}/{operation}')
def action(sid: str, operation: str, body: dict):
    return invoke(online.call, sid, operation, body)
