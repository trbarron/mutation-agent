from age_gate.rules import allowed


def test_child():
    assert not allowed(5)


def test_adult():
    assert allowed(30)
