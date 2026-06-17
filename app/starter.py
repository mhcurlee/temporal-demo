import asyncio
import sys
from uuid import uuid4

from temporalio.client import Client

from app.workflows import ConfigureUbuntuWorkflow


async def main() -> None:
    vm_host = sys.argv[1]
    vm_user = sys.argv[2] if len(sys.argv) > 2 else "ubuntu"

    client = await Client.connect("localhost:7233")

    result = await client.execute_workflow(
        ConfigureUbuntuWorkflow.run,
        args=[vm_host, vm_user],
        id=f"configure-ubuntu-{uuid4()}",
        task_queue="ansible-task-queue",
    )

    print(result)


if __name__ == "__main__":
    asyncio.run(main())
