import asyncio
import os
import httpx
from app.services.meta_graph import GRAPH_BASE

async def fetch():
    token = os.environ.get("META_ACCESS_TOKEN", "PLACEHOLDER_TOKEN")
    if token == "PLACEHOLDER_TOKEN":
        print("Please set the META_ACCESS_TOKEN environment variable.")
        return
    resp = await httpx.AsyncClient().get(
        f'{GRAPH_BASE}/994218516456571/activities',
        params={
            'access_token': token,
            'fields': 'id,actor_business_id,actor_id,category,event_type,timestamp'
        }
    )
    print(resp.json())

if __name__ == "__main__":
    asyncio.run(fetch())
