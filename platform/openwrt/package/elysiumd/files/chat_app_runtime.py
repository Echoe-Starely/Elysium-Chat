"""Local control sockets for Chat workers running under the OS supervisor."""

import asyncio
import os
import stat


async def listen(handler, path, *, limit):
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            raise OSError("invalid Chat control socket")
        os.unlink(path)
    except FileNotFoundError:
        pass
    return await asyncio.start_unix_server(handler, str(path), limit=limit)
