import pytest

from vpsdoctor_mcp import confirm
from vpsdoctor_mcp.confirm import LIFETIME, CodeError, Codes

RESTART = ("vps", "restart_service.sh", "nginx")


def test_a_code_works_once():
    codes = Codes()
    code = codes.give(RESTART)
    codes.use(f" {code.upper()} ", RESTART)
    with pytest.raises(CodeError, match="already been used"):
        codes.use(code, RESTART)


@pytest.mark.parametrize(
    "other",
    [
        ("vps", "restart_service.sh", "mariadb"),
        ("other", "restart_service.sh", "nginx"),
        ("vps", "unban_ip.sh", "nginx"),
    ],
)
def test_a_code_is_only_for_its_action(other):
    codes = Codes()
    code = codes.give(RESTART)
    with pytest.raises(CodeError, match="different action"):
        codes.use(code, other)
    with pytest.raises(CodeError):  # and trying it elsewhere spends it
        codes.use(code, RESTART)


def test_a_code_expires(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(confirm.time, "monotonic", lambda: now[0])
    codes = Codes()
    late, early = codes.give(RESTART), codes.give(RESTART)
    now[0] += LIFETIME - 1
    codes.use(early, RESTART)
    now[0] += 1
    with pytest.raises(CodeError, match="expired"):
        codes.use(late, RESTART)


def test_a_wrong_guess_cancels_the_codes_of_that_action():
    codes = Codes()
    code = codes.give(RESTART)
    unban = ("vps", "unban_ip.sh", "203.0.113.7", "sshd")
    other = codes.give(unban)
    with pytest.raises(CodeError, match="wrong"):
        codes.use("00000000", RESTART)
    with pytest.raises(CodeError):
        codes.use(code, RESTART)
    codes.use(other, unban)


def test_codes_are_not_predictable():
    codes = Codes()
    given = {codes.give(RESTART) for _ in range(200)}
    assert len(given) == 200
