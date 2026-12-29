"""Files that tests read as input aren't source code or tests."""
import pytest

from dragonscan.checks import scan
from dragonscan.repo import MAX_BYTES, Repo

CODE = "x = 1\n" * 20


def checks(root):
    return {c.name: c for c in scan(Repo(root))["checks"]}


@pytest.mark.parametrize("path", ["testdata/a.py", "pkg/testdata/deep/a.py", "tests/testdata/a.py", "pkg/testdata/a_test.py"])
def test_test_data_is_neither_source_nor_tests(make, path):
    r = Repo(make({path: CODE, "app.py": CODE}))
    assert (r.source, r.tests) == (["app.py"], [])


@pytest.mark.parametrize("path", ["corpus/a.py", "fixtures/a.py", "testdata.py", "mytestdata/a.py", "testdata_tools/a.py"])
def test_names_that_can_hold_real_code_still_count(make, path):
    assert Repo(make({path: CODE})).source == [path]


def test_a_huge_test_data_file_does_not_hide_the_quality_score(make):
    found = checks(make({"testdata/big.py": "#" * (MAX_BYTES + 1), "app.py": CODE, "test_app.py": CODE}))
    assert all(found[x].ratio is not None for x in ("File size", "Nesting depth", "Duplication", "Automated tests"))


def test_a_huge_source_file_still_leaves_quality_unscored(make):
    found = checks(make({"big.py": "#" * (MAX_BYTES + 1), "app.py": CODE, "test_app.py": CODE}))
    assert found["File size"].ratio is None and "big.py" in found["File size"].evidence


def test_test_data_does_not_count_as_having_tests(make):
    assert checks(make({"app.py": CODE, "testdata/a_test.py": CODE}))["Automated tests"].ratio == 0
