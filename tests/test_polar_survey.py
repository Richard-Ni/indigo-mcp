import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_preview_and_execute(tmp_path, monkeypatch):
    from indigo_mcp import polar_survey as p
    lat, lon = 26.7, 100.0
    site = dict(mount='LX', camera='CCD', latitude_deg=lat, longitude_deg=lon)
    monkeypatch.setattr(p, 'sky_visibility', AsyncMock(return_value=json.dumps(dict(site, longitude_east_deg=lon))))
    prep = AsyncMock(return_value=site)
    monkeypatch.setattr(p, 'preflight', prep)
    c = AsyncMock(host='localhost', port=1)
    c.request_and_collect.return_value = []
    result = json.loads(await p.survey(c, {}))
    assert len(result['points']) == 24 and not prep.await_count
    with pytest.raises(ValueError):
        await p.survey(c, {'execute':True})
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    slew = AsyncMock(return_value=datetime.now(timezone.utc)); monkeypatch.setattr(p, 'slew_settle', slew)
    capture = AsyncMock(return_value=dict(ra_hours=2.,dec_deg=45.,epoch='J2000',exposure_mid_utc=datetime.now(timezone.utc).isoformat(),timing_source='fixture'))
    monkeypatch.setattr(p, 'solve_one', capture)
    monkeypatch.setattr(p, 'fit', lambda samples,lat: {'count':len(samples)})
    monkeypatch.setattr(p, 'mechanical_hadec', lambda *args: (1.,45.))
    park = AsyncMock(); monkeypatch.setattr(p, 'park_verify', park)
    monkeypatch.setattr(p, 'solver_exposure', AsyncMock(return_value=1.))
    result = json.loads(await p.survey(c, {'execute':True,'pressure_hpa':800,'temp_c':10}))
    assert slew.await_count == capture.await_count == 24 and park.await_count == 1
    assert result['fit']['count']==24 and result['park_verified']
    capture.side_effect = RuntimeError('solve failed')
    result = json.loads(await p.survey(c, {'execute':True,'pressure_hpa':800,'temp_c':10}))
    assert result['status']=='failed' and 'fit' not in result and result['park_verified']