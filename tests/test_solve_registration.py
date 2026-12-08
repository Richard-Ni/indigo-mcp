from indigo_mcp.tools import TOOLS


def test_plate_solve_accepts_default_device():
    schemas = {tool.name: tool.model_dump(by_alias=True)['inputSchema'] for tool in TOOLS}
    assert 'indigo_plate_solve' in schemas
    assert not schemas['indigo_plate_solve'].get('required')