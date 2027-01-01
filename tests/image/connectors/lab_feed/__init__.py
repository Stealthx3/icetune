# SPDX-License-Identifier: GPL-3.0-or-later
"""Only for tests/image, which mounts it beside the built-in connectors. It finds nothing."""
from icetune import sdk


class LabFeed(sdk.Connector):
    async def search(self, query, kinds, limit, cursor):
        return sdk.Page([])
