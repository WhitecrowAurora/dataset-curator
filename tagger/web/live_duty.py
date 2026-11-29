"""调整正在执行的调度分片或本地任务的占空比。"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


class Duty(BaseModel):
    duty_cycle: float = Field(ge=0.05, le=1.0, allow_inf_nan=False)


def router(center, manager):
    routes = APIRouter()

    @routes.put('/api/center/duty')
    def center_duty(body: Duty):
        with center.runtime.lock, center._lock:
            config = center.config()
            if not config['guard']:
                raise HTTPException(409, '请先在本机配置中开启硬件保护')
            center.save_config(guard_policy={**config['guard_policy'], 'duty_cycle': body.duty_cycle})
        return {'requested': body.duty_cycle}

    @routes.put('/api/jobs/{job_id}/duty')
    def job_duty(job_id: str, body: Duty):
        job = manager.get(job_id)
        if not job:
            raise HTTPException(404, '任务不存在')
        with job._lock:
            if job.status not in ('running', 'paused') or not job.guard:
                raise HTTPException(409, '当前任务没有运行中的硬件保护')
            return job.guard.set_duty(body.duty_cycle)

    return routes
