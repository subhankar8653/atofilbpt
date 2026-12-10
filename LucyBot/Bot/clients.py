import asyncio
import logging
from info import *
from pyrogram import Client
from LucyBot.util.config_parser import TokenParser
from . import multi_clients, work_loads, client_dc_map, client_failures, Codeflix


async def initialize_clients():
    multi_clients[0] = Codeflix
    work_loads[0] = 0
    client_failures[0] = 0
    try:
        client_dc_map[0] = await Codeflix.storage.dc_id()
    except Exception:
        client_dc_map[0] = None
    all_tokens = TokenParser().parse_from_env()
    if not all_tokens:
        print("No additional clients found, using default client")
        return
    
    async def start_client(client_id, token):
        try:
            print(f"Starting - Client {client_id}")
            if client_id == len(all_tokens):
                await asyncio.sleep(2)
                print("This will take some time, please wait...")
            client = await Client(
                name=str(client_id),
                api_id=API_ID,
                api_hash=API_HASH,
                bot_token=token,
                sleep_threshold=SLEEP_THRESHOLD,
                no_updates=True,
                in_memory=True
            ).start()
            work_loads[client_id] = 0
            client_failures[client_id] = 0
            try:
                client_dc_map[client_id] = await client.storage.dc_id()
            except Exception:
                client_dc_map[client_id] = None
            return client_id, client
        except Exception:
            logging.error(f"Failed starting Client - {client_id} Error:", exc_info=True)
            return None

    results = await asyncio.gather(*[start_client(i, token) for i, token in all_tokens.items()])
    multi_clients.update({cid: cl for cid, cl in (r for r in results if r)})
    if len(multi_clients) != 1:
        import info
        info.MULTI_CLIENT = True
        print(f"Multi-Client Mode Enabled ({len(multi_clients)} clients)")
    else:
        print("No additional clients were initialized, using default client")
