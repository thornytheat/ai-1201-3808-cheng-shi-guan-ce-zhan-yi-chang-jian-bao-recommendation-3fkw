from copy import deepcopy
import json
from pathlib import Path

import pytest

from stationbrief.desk import Desk
from stationbrief.incident_roster.contracts import Principal
from stationbrief.watch_preferences.service import parse
from stationbrief.settings import REQUEST_FIELDS


DATA = Path(__file__).resolve().parents[1] / 'sample_data'


@pytest.fixture
def opening():
    return json.loads((DATA / 'bulletin-opening.json').read_text(encoding='utf-8'))


@pytest.fixture
def incident():
    return json.loads((DATA / 'bulletin-change-notice.json').read_text(encoding='utf-8'))


@pytest.fixture
def payload():
    return json.loads((DATA / 'first-bulletin-request.json').read_text(encoding='utf-8'))


@pytest.fixture
def principal():
    return Principal('preview-operator', frozenset(('bulletin-desk',)), True)


@pytest.fixture
def desk(tmp_path, opening):
    live = Desk(tmp_path / 'desk.sqlite')
    initial = live.publish(deepcopy(opening))
    assert initial['generation'] == 1
    return live


@pytest.fixture
def request_args(payload):
    return parse(payload, REQUEST_FIELDS)


@pytest.fixture
def snapshot(desk, request_args):
    with desk.editions.connection() as con:
        return desk.editions.view(con, request_args.at, request_args.scope)
