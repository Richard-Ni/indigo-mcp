import unittest
from indigo_mcp.protocol import Item, Property, PropertyState
from indigo_mcp.mount_status import inspect_mount_status


class ReadOnlyClient:
    def __init__(self, properties):
        self.properties = properties

    async def request_and_collect(self, device='', prop_name='', collect_timeout=3):
        return [p for p in self.properties if p.device == device and p.name == prop_name]


def prop(device, name, state=PropertyState.OK, **items):
    return Property(device=device, name=name, state=state,
                    items=[Item(name=k, value=v) for k, v in items.items()])


class MountStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_reports_busy_and_missing_properties(self):
        client = ReadOnlyClient([
            prop('Mount Agent', 'FILTER_MOUNT_LIST', NONE=False, **{'Mount LX200': True}),
            prop('Mount LX200', 'CONNECTION', CONNECTED=True, DISCONNECTED=False),
            prop('Mount Agent', 'MOUNT_EQUATORIAL_COORDINATES', RA=12.0, DEC=30.0),
            prop('Imager Agent', 'AGENT_START_PROCESS', PropertyState.BUSY),
        ])
        report = await inspect_mount_status(client)
        self.assertEqual(report['selected_mount'], 'Mount LX200')
        self.assertEqual(report['observations']['Mount LX200.CONNECTION']['items']['CONNECTED'], True)
        self.assertIn('Imager Agent.AGENT_START_PROCESS: Busy', report['warnings'])
        self.assertIn('Mount Agent.MOUNT_PARK', report['missing'])
        self.assertFalse(report['mechanical_safety_verified'])

    async def test_ambiguous_selection_and_invalid_coordinates(self):
        client = ReadOnlyClient([
            prop('Mount Agent', 'FILTER_MOUNT_LIST', NONE=False, A=True, B=True),
            prop('Mount Agent', 'MOUNT_EQUATORIAL_COORDINATES', RA=25, DEC=0),
        ])
        report = await inspect_mount_status(client)
        self.assertIsNone(report['selected_mount'])
        self.assertIn('Mount Agent.FILTER_MOUNT_LIST: ambiguous or absent selection', report['warnings'])
        self.assertIn('Mount Agent.MOUNT_EQUATORIAL_COORDINATES: invalid coordinates', report['warnings'])
