import asyncio
import unittest
from unittest.mock import patch

from indigo_mcp.capture_preview import capture_preview, wait_for_preview
from indigo_mcp.protocol import parse_message
from indigo_mcp.tools import handle_tool


def event(name, state, value=None):
    import json
    kind = 'setBLOBVector' if name == 'CCD_PREVIEW_IMAGE' else 'setNumberVector'
    return parse_message(json.dumps({kind: {'device': 'Camera', 'name': name, 'state': state, 'items': [{'name': 'IMAGE' if kind == 'setBLOBVector' else 'EXPOSURE', 'value': value}]}}))


async def messages(events):
    for item in events:
        yield item


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_camera_without_streaming_can_capture(self):
        class Camera:
            host = 'localhost'
            port = 7624

            async def request_and_collect(self, device, prop_name):
                if prop_name == 'CCD_STREAMING':
                    return []
                if prop_name == 'CONNECTION':
                    from indigo_mcp.protocol import Item, Property
                    return [Property(items=[Item(name='CONNECTED', value=True)])]
                return [event(prop_name, 'Ok')]

            async def set_number(self, device, prop_name, items):
                pass

            def listen(self, timeout):
                return messages([
                    event('CCD_EXPOSURE', 'Busy', 1),
                    event('CCD_PREVIEW_IMAGE', 'Busy'),
                    event('CCD_PREVIEW_IMAGE', 'Ok', '/blob/0x2.jpeg'),
                    event('CCD_EXPOSURE', 'Ok', 0),
                ])

        with patch('indigo_mcp.capture_preview.download_preview', return_value=b'jpeg'):
            self.assertEqual(await capture_preview(Camera(), 'Camera', 1), b'jpeg')

    async def test_capture_tools_share_same_camera_lock(self):
        from types import SimpleNamespace

        calls = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def preview(*args):
            calls.append('preview')
            started.set()
            await release.wait()
            return b'jpeg'

        async def capture(*args):
            calls.append('capture')
            return '[]'

        with patch('indigo_mcp.tools.capture_preview', preview), patch('indigo_mcp.tools._handle_capture_image', capture):
            first = asyncio.create_task(handle_tool(SimpleNamespace(host='localhost', port=7624), 'indigo_capture_preview', {'device': 'Camera', 'exposure': 1}))
            await started.wait()
            second = asyncio.create_task(handle_tool(SimpleNamespace(host='localhost', port=7624), 'indigo_capture_image', {'device': 'Camera', 'exposure': 2}))
            await asyncio.sleep(0)
            try:
                self.assertEqual(calls, ['preview'])
            finally:
                release.set()
                await asyncio.gather(first, second)
        self.assertEqual(calls, ['preview', 'capture'])

    async def test_waits_for_new_preview_and_exposure_completion(self):
        events = [event('CCD_PREVIEW_IMAGE', 'Ok', '/blob/0x1.jpeg'),
                  event('CCD_EXPOSURE', 'Busy', 1),
                  event('CCD_PREVIEW_IMAGE', 'Busy'),
                  event('CCD_PREVIEW_IMAGE', 'Ok', '/blob/0x2.jpeg'),
                  event('CCD_EXPOSURE', 'Ok', 0)]
        self.assertEqual(await wait_for_preview(messages(events), 'Camera', 1), '/blob/0x2.jpeg')

    async def test_old_preview_not_accepted(self):
        with self.assertRaises(TimeoutError):
            await wait_for_preview(messages([event('CCD_PREVIEW_IMAGE', 'Ok', '/blob/0x1.jpeg')]), 'Camera', 1)

    async def test_exposure_failure(self):
        with self.assertRaises(RuntimeError):
            await wait_for_preview(messages([event('CCD_EXPOSURE', 'Alert', 0)]), 'Camera', 1)
