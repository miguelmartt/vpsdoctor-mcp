import pytest

from vpsdoctor_mcp.config import SETTINGS, ConfigError, load_servers, not_settings

ENV = {"VPS_HOST": "vps.example.com", "VPS_USER": "vpsdoctor-mcp", "VPS_SSH_KEY_PATH": "~/key"}


def load(**changes):
    servers = load_servers({**ENV, **changes})
    assert len(servers) == 1
    return next(iter(servers.values()))


def test_the_settings_of_0_2_1_still_work():
    server = load(
        VPS_PORT="2222",
        SCRIPTS_DIR="/srv/doctor/",
        ALLOWED_SERVICES="nginx, mariadb ,docker",
        SSH_CONNECT_TIMEOUT="5",
        COMMAND_TIMEOUT="30",
        BACKUP_MARKER_PATH="/not/used",
    )
    assert (server.name, server.host, server.port) == ("vps.example.com", "vps.example.com", 2222)
    assert server.scripts_dir == "/srv/doctor"
    assert server.allowed_services == ("nginx", "mariadb", "docker")
    assert (server.connect_timeout, server.command_timeout) == (5, 30)
    assert "~" not in server.key_path


def test_defaults():
    server = load(VPS_PORT="", COMMAND_TIMEOUT="")  # empty is what many clients send for "not set"
    assert (server.port, server.command_timeout, server.connect_timeout) == (22, 20, 10)
    assert server.scripts_dir == "/opt/vpsdoctor-mcp"
    assert server.allowed_services == ("nginx",)
    assert (server.read_only, server.confirm) == (False, "auto")


def test_an_empty_list_of_services_means_none():
    assert load(ALLOWED_SERVICES="").allowed_services == ()


def test_an_empty_variable_does_not_undo_the_one_of_all_the_servers():
    shared = {"VPS_READ_ONLY": "true", "VPS_CONFIRM": "person", "VPS_PORT": "2222"}
    empty = {f"{name}_DB": " " for name in (*shared, "ALLOWED_SERVICES")}
    env = {**ENV, "VPS_SERVERS": "db", "VPS_HOST_DB": "10.0.0.2", "ALLOWED_SERVICES": "nginx"}
    db = load_servers({**env, **shared, **empty})["db"]
    assert (db.read_only, db.confirm, db.port) == (True, "person", 2222)
    assert db.allowed_services == ()  # but in a list it means none


@pytest.mark.parametrize("host", ["root@vps", "vps:2222", "[::1]:2222", "ssh://vps", "a b"])
def test_addresses_with_something_else(host):
    with pytest.raises(ConfigError, match="VPS_HOST must be only the address"):
        load(VPS_HOST=host)


@pytest.mark.parametrize("host", ["2001:db8::1", "[2001:db8::1]"])
def test_an_ipv6_address(host):
    assert load(VPS_HOST=host).host == "2001:db8::1"


def test_names_that_do_nothing():
    """Whoever writes VPS_READONLY=true believes that the server is protected."""
    env = {**ENV, "VPS_READONLY": "true", "VPS_CONFIRM_WEB": "person", "VPS_READ_ONLY_DB": "yes",
           "ALLOWED_SERVICES_WEB": "nginx", "PATH": "/bin", "SSH_AUTH_SOCK": "x"}  # fmt: skip
    assert not_settings(env, ["db"]) == ["ALLOWED_SERVICES_WEB", "VPS_CONFIRM_WEB", "VPS_READONLY"]


def test_the_list_of_settings_has_the_ones_that_are_read():
    class Environment(dict):
        read = set()

        def get(self, name, default=None):
            self.read.add(name)
            return super().get(name, default)

        def __contains__(self, name):
            self.read.add(name)
            return super().__contains__(name)

    load_servers(Environment(ENV))
    assert Environment.read == set(SETTINGS)


def test_it_says_everything_that_is_wrong_at_once():
    with pytest.raises(ConfigError) as error:
        load_servers(
            {"VPS_HOST": "root@vps", "VPS_PORT": "ssh", "COMMAND_TIMEOUT": "0", "VPS_CONFIRM": "no",
             "VPS_READ_ONLY": "maybe", "SCRIPTS_DIR": "scripts", "ALLOWED_SERVICES": "nginx;id",
             "VPS_KNOWN_HOSTS": "C:\\Users\ana"}
        )  # fmt: skip
    for expected in (
        "Missing required environment variables: VPS_USER, VPS_SSH_KEY_PATH",
        "VPS_HOST must be only the address",
        "VPS_PORT must be a number from 1 to 65535, not 'ssh'",
        "COMMAND_TIMEOUT must be a number",
        "VPS_CONFIRM must be auto or person",
        "VPS_READ_ONLY must be true or false",
        "SCRIPTS_DIR must be an absolute path",
        "ALLOWED_SERVICES has something that is not a service name: 'nginx;id'",
        "VPS_KNOWN_HOSTS has a control character: in a file, write it without double quotes",
    ):
        assert expected in str(error.value)


@pytest.mark.parametrize("name", ["nginx", "php8.3-fpm", "wg-quick@wg0", "docker:my_app-1"])
def test_service_names(name):
    assert load(ALLOWED_SERVICES=name).allowed_services == (name,)


@pytest.mark.parametrize("name", ["-H", "a b", "../x", "docker:", "nginx;id", "$(id)", "docker:-f"])
def test_names_that_are_not_services(name):
    with pytest.raises(ConfigError):
        load(ALLOWED_SERVICES=name)


def test_what_can_be_restarted():
    server = load(ALLOWED_SERVICES="nginx,redis", READ_ONLY_SERVICES="redis,postgresql")
    assert server.services == ("nginx", "redis", "postgresql")
    assert [s for s in server.services if server.can_restart(s)] == ["nginx"]
    assert not load(VPS_READ_ONLY="true").can_restart("nginx")


def test_several_servers():
    servers = load_servers(
        {**ENV, "VPS_SERVERS": "web, db-1", "VPS_HOST_WEB": "10.0.0.1", "VPS_HOST_DB_1": "10.0.0.2",
         "ALLOWED_SERVICES": "nginx", "ALLOWED_SERVICES_DB_1": "postgresql",
         "VPS_READ_ONLY_DB_1": "yes"}
    )  # fmt: skip
    web, db = servers["web"], servers["db-1"]
    assert (web.host, web.label, db.host) == ("10.0.0.1", "web (10.0.0.1)", "10.0.0.2")
    assert web.user == db.user == "vpsdoctor-mcp"
    assert (web.allowed_services, db.allowed_services) == (("nginx",), ("postgresql",))
    assert (web.read_only, db.read_only) == (False, True)


def test_a_server_without_address_is_never_another_one():
    with pytest.raises(ConfigError, match="VPS_HOST_DB"):
        load_servers({**ENV, "VPS_SERVERS": "web,db", "VPS_HOST_WEB": "10.0.0.1"})


@pytest.mark.parametrize("names", ["web,web", "Web", "a b", "web;id"])
def test_names_of_servers(names):
    with pytest.raises(ConfigError, match="VPS_SERVERS"):
        load_servers({**ENV, "VPS_SERVERS": names})
