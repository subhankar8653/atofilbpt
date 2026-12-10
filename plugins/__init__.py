
from aiohttp import web
from .route import routes, cors_middleware
from asyncio import sleep
from datetime import datetime
from database.users_chats_db import db
from database.poster_cache_db import ensure_index
from info import LOG_CHANNEL
from database.media_meta_db import MongoMetaStore
from LucyBot.meta import resolver as meta_resolver
from LucyBot.util.custom_dl import decay_client_failures
import asyncio

async def web_server():
    await ensure_index()  # poster cache ka MongoDB index ready karo
    store = MongoMetaStore()          # persistent poster/banner/type cache (survives restarts)
    await store.ensure_index()
    meta_resolver.set_store(store)
    web_app = web.Application(client_max_size=30000000, middlewares=[cors_middleware])
    web_app.add_routes(routes)

    async def _start_background(app):
        app["decay_task"] = asyncio.create_task(decay_client_failures())

    async def _stop_background(app):
        app["decay_task"].cancel()
        await meta_resolver.close()

    web_app.on_startup.append(_start_background)
    web_app.on_cleanup.append(_stop_background)
    return web_app

async def check_expired_premium(client):
    while 1:
        data = await db.get_expired(datetime.now())
        for user in data:
            user_id = user["id"]
            await db.remove_premium_access(user_id)
            try:
                user = await client.get_users(user_id)
                await client.send_message(
                    chat_id=user_id,
                    text=f"<b>ʜᴇʏ {user.mention},\n\n𝑌𝑜𝑢𝑟 𝑃𝑟𝑒𝑚𝑖𝑢𝑚 𝐴𝑐𝑐𝑒𝑠𝑠 𝐻𝑎𝑠 𝐸𝑥𝑝𝑖𝑟𝑒𝑑 𝑇ℎ𝑎𝑛𝑘 𝑌𝑜𝑢 𝐹𝑜𝑟 𝑈𝑠𝑖𝑛𝑔 𝑂𝑢𝑟 𝑆𝑒𝑟𝑣𝑖𝑐𝑒 😊. 𝐼𝑓 𝑌𝑜𝑢 𝑊𝑎𝑛𝑡 𝑇𝑜 𝑇𝑎𝑘𝑒 𝑃𝑟𝑒𝑚𝑖𝑢𝑚 𝐴𝑔𝑎𝑖𝑛, 𝑇ℎ𝑒𝑛 𝐶𝑙𝑖𝑐𝑘 𝑂𝑛 𝑇ℎ𝑒 /plan 𝐹𝑜𝑟 𝑇ℎ𝑒 𝐷𝑒𝑡𝑎𝑖𝑙𝑠 𝑂𝐹 𝑇ℎ𝑒 𝑃𝑙𝑎𝑛𝑠..</b>"
                )
                await client.send_message(LOG_CHANNEL, text=f"<b>#Premium_Expire\n\nUser name: {user.mention}\nUser id: <code>{user_id}</code>")
            except Exception as e:
                print(e)
            await sleep(0.5)
        await sleep(1)

