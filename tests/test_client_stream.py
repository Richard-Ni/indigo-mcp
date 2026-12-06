import asyncio
import json
import unittest
from indigo_mcp.client import IndigoClient


class ClientStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_consecutive_json_objects_without_newlines(self):
        data = json.dumps({'defNumberVector': {'device': 'Mount Agent', 'name': 'MOUNT_EQUATORIAL_COORDINATES', 'state': 'Ok', 'items': [{'name': 'RA', 'value': 12.5}, {'name': 'DEC', 'value': -20.0}]}}).encode()
        other = json.dumps({'message': {'message': 'test'}}).encode()
        async def serve(reader, writer):
            await reader.read(4096)
            writer.write(other + data[:20])
            await writer.drain()
            await asyncio.sleep(0.01)
            writer.write(data[20:])
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        async with server:
            async with IndigoClient('127.0.0.1', server.sockets[0].getsockname()[1]) as client:
                props = await client.request_and_collect(device='Mount Agent', prop_name='MOUNT_EQUATORIAL_COORDINATES', collect_timeout=0.1)
        self.assertEqual(len(props), 1)
        self.assertEqual(props[0].get_item('RA').value, 12.5)
        self.assertEqual(props[0].get_item('DEC').value, -20.0)

    async def test_collection_has_total_timeout(self):
        async def serve(reader, writer):
            await reader.read(4096)
            try:
                while True:
                    writer.write(b'{"message":{"message":"update"}}\n')
                    await writer.drain()
                    await asyncio.sleep(0.01)
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                writer.close()
        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        async with server:
            async with IndigoClient('127.0.0.1', server.sockets[0].getsockname()[1]) as client:
                self.assertEqual(await asyncio.wait_for(client.request_and_collect(collect_timeout=0.1), 0.5), [])
