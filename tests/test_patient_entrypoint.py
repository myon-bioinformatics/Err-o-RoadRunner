import json

import erroroadrunner as err
from errlib.guide import build


def test_unquoted_guide(capsys):
    assert err.main(["guide", "No module named yaml", "--json"]) == 0
    explicit = json.loads(capsys.readouterr().out)
    assert err.main(["guide", "No", "module", "named", "yaml", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == explicit
    assert explicit


def test_diagnose_alias(capsys):
    assert err.main(["triage", "No", "module", "named", "yaml"]) == 0
    expected = capsys.readouterr().out
    assert err.main(["diagnose", "No", "module", "named", "yaml"]) == 0
    assert capsys.readouterr().out == expected


def test_public_guide():
    graph = build()
    assert err.guide("ImportError", guide=graph) == err.guide("ImportError")
    assert err.guide("ImportError", guide=graph)


def test_public_diagnose():
    error = "ModuleNotFoundError: No module named 'yaml'"
    diagnosed = err.diagnose(stderr_text=error, exit_code=1).lines()
    assert diagnosed == err.triage(stderr_text=error, exit_code=1).lines()
    assert any("yaml" in line for line in diagnosed)
