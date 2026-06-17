from __future__ import annotations

from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from app.activities import run_ansible_playbook


@workflow.defn
class ConfigureUbuntuWorkflow:
    @workflow.run
    async def run(self, vm_host: str, vm_user: str = "ubuntu") -> dict:
        return await workflow.execute_activity(
            run_ansible_playbook,
            args=[vm_host, vm_user],
            start_to_close_timeout=timedelta(minutes=20),
            retry_policy=None,
        )
