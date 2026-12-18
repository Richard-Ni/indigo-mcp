import asyncio
import json
import unittest
from collections import deque

from mcp.types import TextContent

from indigo_mcp.client import IndigoClient
from indigo_mcp.protocol import Property, parse_message
from indigo_mcp.tools import handle_tool

SOLVER = 'Plate Solve Agent'
IMAGER = 'Imager Agent'
CAMERA = 'EDS Camera'
START = 'AGENT_START_PROCESS'
WCS = 'AGENT_PLATESOLVER_WCS'
SOLUTION = dict(RA=12.375, DEC=-33.125, EPOCH=2000, WIDTH=2.5, HEIGHT=1.75,
                ANGLE=47.25, STATE=0, SCALE=0.001, PARITY=1, INDEX=4200)
EXPECTED = dict(ra_hours=12.375, dec_deg=-33.125, epoch_year=2000,
                width_deg=2.5, height_deg=1.75, angle_deg=47.25)


def vector(device, name, state, items, definition=False, message=''):
    switch = name in {START, 'FILTER_RELATED_AGENT_LIST', 'FILTER_CCD_LIST', 'CONNECTION', 'MOUNT_TRACKING'}
    kind = ('def' if definition else 'set') + ('Switch' if switch else 'Number') + 'Vector'
    payload = dict(device=device, name=name, state=state, message=message,
                   items=[dict(name=k, value=v) for k, v in items.items()])
    if switch:
        payload.update(rule='AnyOfMany', perm='rw')
    result = parse_message(json.dumps({kind: payload}))
    assert isinstance(result, Property)
    return result


def run_events(wcs=SOLUTION, process_state='Ok'):
    events = [vector(SOLVER, START, 'Busy', {'SOLVE': True})]
    if wcs is not None:
        events.extend([vector(SOLVER, WCS, 'Busy', dict(SOLUTION, STATE=1)),
                       vector(SOLVER, WCS, 'Ok', wcs)])
    events.append(vector(SOLVER, START, process_state, {'SOLVE': False},
                         message='No star match' if process_state == 'Alert' else ''))
    return events


class Driver(IndigoClient):
    def __init__(self, *runs, exposure='Ok', streaming=None):
        super().__init__('test.invalid', 7624)
        self.runs = deque(runs)
        self.pending = deque()
        self.writes = []
        self.props = {}
        def define(device, name, items, state='Ok'):
            self.props[device, name] = vector(device, name, state, items, definition=True)

        define(SOLVER, 'FILTER_RELATED_AGENT_LIST', {IMAGER: True})
        define(IMAGER, 'FILTER_CCD_LIST', {'NONE': False, CAMERA: True})
        define(IMAGER, START, {'EXPOSURE': False, 'STREAMING': False})
        define(CAMERA, 'CONNECTION', {'CONNECTED': True, 'DISCONNECTED': False})
        define(CAMERA, 'CCD_EXPOSURE', {'EXPOSURE': int(exposure == 'Busy')}, exposure)
        if streaming is not None:
            define(CAMERA, 'CCD_STREAMING', {'COUNT': -1, 'EXPOSURE': 1}, streaming)
        define(SOLVER, START, {'SOLVE': False, 'SYNC': False, 'CENTER': False,
                               'PRECISE_GOTO': False})
        # A valid old solution must not stand in for a fresh result or terminal event.
        define(SOLVER, WCS, dict(SOLUTION, RA=5.0))

    async def connect(self):
        raise AssertionError('test must not open a socket')

    async def request_and_collect(self, device='', prop_name='', collect_timeout=3):
        return [p for (d, n), p in self.props.items()
                if (not device or device == d) and (not prop_name or prop_name == n)]

    async def send_raw(self, data):
        (kind, payload), = json.loads(data).items()
        command = (kind, payload['device'], payload['name'],
                   {i['name']: i['value'] for i in payload['items']})
        self.writes.append(command)
        if command[:3] == ('newSwitchVector', SOLVER, START) and command[3].get('SOLVE'):
            self.pending.extend(self.runs.popleft())

    async def listen(self, timeout=5):
        while self.pending:
            event = self.pending.popleft()
            self.props[event.device, event.name] = event
            yield event


class PlateSolveTests(unittest.IsolatedAsyncioTestCase):
    async def solve(self, driver):
        result = await asyncio.wait_for(handle_tool(driver, 'indigo_plate_solve', {}), 2)
        self.assertEqual(len(result), 1)
        content = result[0]
        assert isinstance(content, TextContent), content
        return content.text

    def assert_solve_only(self, driver, count):
        self.assertEqual(len(driver.writes), count, driver.writes)
        for kind, device, name, items in driver.writes:
            self.assertEqual((kind, device, name), ('newSwitchVector', SOLVER, START))
            self.assertEqual({key for key, value in items.items() if value}, {'SOLVE'})

    async def assert_solution(self, driver):
        text = await self.solve(driver)
        try:
            solution = json.loads(text)
        except ValueError:
            self.fail(f'Expected JSON solution, got {text!r}')
        self.assertIsInstance(solution, dict)
        self.assertEqual({key: solution.get(key) for key in EXPECTED}, EXPECTED)

    async def test_identical_success_requires_two_solve_commands_without_motion(self):
        driver = Driver(run_events(), run_events())
        for count in (1, 2):
            await self.assert_solution(driver)
            self.assert_solve_only(driver, count)
            self.assertFalse(driver.pending, 'returned before terminal process update')

    async def test_second_process_alert_is_not_cached_success(self):
        driver = Driver(run_events(), run_events(process_state='Alert'), streaming='Ok')
        await self.assert_solution(driver)
        self.assertRegex(await self.solve(driver), r'(?i)alert|fail|no star match')
        self.assert_solve_only(driver, 2)

    async def test_busy_camera(self):
        for config in ({'exposure': 'Busy'}, {'streaming': 'Busy'}):
            with self.subTest(config=config):
                driver = Driver(**config)
                self.assertRegex(await self.solve(driver), r'(?i)busy|already (exposing|streaming)')
                self.assert_solve_only(driver, 0)

    async def test_invalid_wcs(self):
        driver = Driver(run_events(dict(SOLUTION, WIDTH=0)))
        text = await self.solve(driver)
        self.assertNotIn('"ra_hours"', text)
        self.assertRegex(text, r'(?i)invalid|width|positive')
        self.assert_solve_only(driver, 1)

    async def test_missing_fresh_wcs(self):
        driver = Driver(run_events(wcs=None))
        self.assertRegex(await self.solve(driver), r'(?i)wcs|timed?\s*out|no solution')
        self.assert_solve_only(driver, 1)

    async def test_event_timeout_after_wcs_before_process_completion(self):
        driver = Driver(run_events()[:-1])
        self.assertRegex(await self.solve(driver), r'(?i)timed?\s*out|incomplete|completion')
        self.assert_solve_only(driver, 1)