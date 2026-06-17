from __future__ import annotations

import os
import tempfile
from pathlib import Path

import ansible_runner
from temporalio import activity


@activity.defn
async def run_ansible_playbook(vm_host: str, vm_user: str) -> dict:
    with tempfile.TemporaryDirectory() as tmpdir:
        private_data_dir = Path(tmpdir)

        project_dir = private_data_dir / "project"
        inventory_dir = private_data_dir / "inventory"
        env_dir = private_data_dir / "env"

        project_dir.mkdir()
        inventory_dir.mkdir()
        env_dir.mkdir()

        playbook_src = Path("/opt/app/ansible/project/configure_ubuntu.yml")
        playbook_dst = project_dir / "configure_ubuntu.yml"
        playbook_dst.write_text(playbook_src.read_text())

        inventory = f"""
[ubuntu_vm]
{vm_host} ansible_user={vm_user} ansible_ssh_private_key_file=/ssh/id_rsa ansible_ssh_common_args='-o StrictHostKeyChecking=no'
"""
        (inventory_dir / "hosts").write_text(inventory)

        result = ansible_runner.run(
            private_data_dir=str(private_data_dir),
            playbook="configure_ubuntu.yml",
            ident=activity.info().workflow_id,
            quiet=True,
        )

        return {
            "status": result.status,
            "rc": result.rc,
            "stdout": result.stdout.read() if result.stdout else "",
        }
