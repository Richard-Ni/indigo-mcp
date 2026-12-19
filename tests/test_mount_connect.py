from indigo_mcp.mount_connect import resolve_driver


def test_resolve_exact_match():
    driver, notes = resolve_driver({"NONE": True, "Mount SynScan": False}, "Mount SynScan")
    assert driver == "Mount SynScan"
    assert notes == []


def test_resolve_keyword_match_for_lx200_pulsar():
    driver, notes = resolve_driver({"NONE": False, "Mount LX200": True}, "LX200 Pulsar")
    assert driver == "Mount LX200"
    assert notes


def test_resolve_keyword_match_for_synscan():
    driver, _ = resolve_driver({"NONE": True, "Mount SynScan": False}, "SynScan")
    assert driver == "Mount SynScan"


def test_resolve_single_candidate_without_preference():
    driver, _ = resolve_driver({"NONE": True, "Mount SynScan": False}, None)
    assert driver == "Mount SynScan"


def test_resolve_ambiguous_returns_none():
    filt = {"NONE": False, "Mount LX200": True, "Mount SynScan": False}
    assert resolve_driver(filt, "Mount TenMicron")[0] is None
    assert resolve_driver(filt, None)[0] is None
