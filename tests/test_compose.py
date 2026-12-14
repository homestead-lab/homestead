"""A Compose file, read into the deployments Homestead would create."""
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_compose as compose

FEATURES = [
    {"id": "igpu", "name": "Intel/AMD iGPU", "host_path": "/dev/dri", "container_path": "/dev/dri"},
    {"id": "coral_usb", "name": "Google Coral USB", "host_path": "/dev/bus/usb", "container_path": "/dev/bus/usb"},
]

PAPERLESS = """
name: paperless
services:
  broker:
    image: docker.io/library/redis:7
    restart: unless-stopped
    volumes:
      - redisdata:/data
  db:
    image: docker.io/library/postgres:16
    environment:
      POSTGRES_DB: paperless
      POSTGRES_USER: paperless
      POSTGRES_PASSWORD: ${DB_PASSWORD:-paperless}
    volumes:
      - pgdata:/var/lib/postgresql/data
  webserver:
    image: ghcr.io/paperless-ngx/paperless-ngx:latest
    depends_on:
      - db
      - broker
    ports:
      - "8000:8000"
    volumes:
      - data:/usr/src/paperless/data
      - ./consume:/usr/src/paperless/consume
    environment:
      PAPERLESS_REDIS: redis://broker:6379
      PAPERLESS_DBHOST: db
      USERMAP_UID: 1000
volumes:
  data:
  pgdata:
  redisdata:
"""


def convert(text, **kwargs):
    kwargs.setdefault("features", FEATURES)
    return compose.convert(text, **kwargs)


def service(report, name):
    return next(row for row in report["services"] if row["name"] == name)


class ComposeTests(unittest.TestCase):
    def test_a_file_indented_with_tabs_is_read_and_says_so(self):
        report = convert("services:\n\tweb:\n\t\timage: nginx\n\t\tports:\n\t\t\t- \"8080:80\"\n")

        self.assertEqual([], report["errors"])
        self.assertEqual(["web"], [row["name"] for row in report["services"]])
        self.assertEqual({"width": 2, "lines": 4}, report["untab"])
        self.assertEqual(2, report["notes"][0]["line"])
        self.assertIn("tabs", report["notes"][0]["message"])

    def test_a_real_stack_reads_cleanly(self):
        report = convert(PAPERLESS)

        self.assertTrue(report["ok"], report["errors"] + [e for s in report["services"] for e in s["errors"]])
        self.assertEqual(["broker", "db", "webserver"], sorted(s["name"] for s in report["services"]))
        self.assertLess(report["order"].index("db"), report["order"].index("webserver"))
        self.assertLess(report["order"].index("broker"), report["order"].index("webserver"))

    def test_the_web_service_keeps_its_port_env_and_volumes(self):
        web = service(convert(PAPERLESS), "webserver")["config"]

        self.assertEqual([{"container": 8000, "host": 8000, "protocol": "TCP", "expose": True}], web["ports"])
        self.assertEqual("loadbalancer", web["network_mode"])
        self.assertEqual("1000", web["env"]["USERMAP_UID"], "numbers become strings for the container")
        data = next(v for v in web["volumes"] if v["path"] == "/usr/src/paperless/data")
        self.assertEqual(("data", "new-rwo", True), (data["source"], data["kind"], data["create"]))

    def test_a_host_folder_becomes_a_new_volume_and_says_its_data_is_not_copied(self):
        row = service(convert(PAPERLESS), "webserver")

        consume = next(v for v in row["config"]["volumes"] if v["path"] == "/usr/src/paperless/consume")
        self.assertEqual("webserver-consume", consume["source"])
        self.assertEqual("./consume", consume["template_source"])
        self.assertTrue(any("not copied" in n["message"] for n in row["notes"]))

    def test_services_reached_by_name_get_an_address_inside_the_cluster(self):
        """Compose lets redis be found by name; Kubernetes needs a Service for that."""
        report = convert(PAPERLESS)

        broker, db = service(report, "broker")["config"], service(report, "db")["config"]
        self.assertEqual(("internal", 6379), (broker["network_mode"], broker["ports"][0]["container"]))
        self.assertEqual(("internal", 5432), (db["network_mode"], db["ports"][0]["container"]))

    def test_a_default_fills_an_unset_variable_and_a_given_one_wins(self):
        self.assertEqual("paperless", service(convert(PAPERLESS), "db")["config"]["env"]["POSTGRES_PASSWORD"])

        given = convert(PAPERLESS, variables_text="DB_PASSWORD='s3cret'\n")
        self.assertEqual("s3cret", service(given, "db")["config"]["env"]["POSTGRES_PASSWORD"])

    def test_a_missing_variable_is_named_with_its_line(self):
        report = convert("services:\n  app:\n    image: app:${TAG}\n")

        self.assertEqual(["TAG"], report["variables"]["missing"])
        self.assertEqual(3, report["warnings"][0]["line"])

    def test_an_unset_variable_is_an_empty_value_not_a_shell_lookup(self):
        report = convert("""services:
  app:
    image: app
    environment:
      PASSWORD: ${PW}
""")

        row = service(report, "app")
        self.assertEqual({"PASSWORD": ""}, row["config"]["env"])
        self.assertEqual([], row["warnings"], "the missing variable is said once, at file level")

    def test_a_bare_key_still_comes_from_the_variables(self):
        report = convert("""services:
  app:
    image: app
    environment:
      - TOKEN
""", variables_text="TOKEN=abc")

        self.assertEqual({"TOKEN": "abc"}, service(report, "app")["config"]["env"])

    def test_a_required_variable_is_an_error(self):
        report = convert("services:\n  app:\n    image: app\n    environment:\n      KEY: ${KEY:?set a key}\n")

        self.assertFalse(report["ok"])
        self.assertEqual(5, report["errors"][0]["line"])
        self.assertIn("set a key", report["errors"][0]["message"])

    def test_a_yaml_mistake_points_at_its_line(self):
        report = convert("services:\n  app:\n    image: app\n     ports: []\n")

        self.assertFalse(report["ok"])
        self.assertEqual(4, report["errors"][0]["line"])

    def test_a_file_without_services_is_refused(self):
        self.assertIn("services", convert("version: '3'\n")["errors"][0]["message"])

    def test_names_are_made_kubernetes_safe_and_the_rename_is_said(self):
        row = service(convert("services:\n  My_App:\n    image: x\n"), "my-app")

        self.assertTrue(any("my-app" in w["message"] for w in row["warnings"]))

    def test_an_existing_workload_blocks_its_service(self):
        report = convert("services:\n  web:\n    image: x\n", existing_workloads={"web"})

        self.assertFalse(report["ok"])
        self.assertIn("already exists", service(report, "web")["errors"][0]["message"])

    def test_an_existing_claim_is_used_rather_than_created(self):
        report = convert("services:\n  web:\n    image: x\n    volumes:\n      - data:/data\nvolumes:\n  data:\n",
                         existing_claims={"data"})

        volume = service(report, "web")["config"]["volumes"][0]
        self.assertEqual(("existing", False), (volume["kind"], volume["create"]))

    def test_an_external_volume_must_exist(self):
        text = "services:\n  web:\n    image: x\n    volumes:\n      - media:/media\nvolumes:\n  media:\n    external: true\n"

        self.assertFalse(convert(text)["ok"])
        self.assertTrue(convert(text, existing_claims={"media"})["ok"])

    def test_a_volume_two_services_mount_is_shared_storage(self):
        text = """services:
  a:
    image: a
    volumes: [shared:/data]
  b:
    image: b
    volumes: [shared:/data]
volumes:
  shared:
"""
        report = convert(text)

        for name in ("a", "b"):
            volume = service(report, name)["config"]["volumes"][0]
            self.assertEqual(("new-rwx", "ReadWriteMany"), (volume["kind"], volume["access_mode"]))

    def test_the_same_port_twice_on_the_shared_address_is_an_error(self):
        text = "services:\n  a:\n    image: a\n    ports: ['80:80']\n  b:\n    image: b\n    ports: ['80:8080']\n"

        self.assertFalse(convert(text)["ok"])
        self.assertTrue(convert(text, vip_mode="auto")["ok"], "separate addresses do not collide")

    def test_ports_in_every_form(self):
        text = """services:
  app:
    image: app
    ports:
      - "53:53/udp"
      - "127.0.0.1:9000:9000"
      - "3000"
      - "7000-7002:7000-7002"
      - target: 443
        published: 8443
        protocol: tcp
"""
        ports = service(convert(text), "app")["config"]["ports"]
        pairs = [(p["host"], p["container"], p["protocol"]) for p in ports]

        self.assertIn((53, 53, "UDP"), pairs)
        self.assertIn((9000, 9000, "TCP"), pairs)
        self.assertIn((3000, 3000, "TCP"), pairs)
        self.assertIn((7002, 7002, "TCP"), pairs)
        self.assertIn((8443, 443, "TCP"), pairs)

    def test_command_entrypoint_user_and_capabilities_carry_over(self):
        text = """services:
  app:
    image: app
    entrypoint: /bin/sh -c
    command: ["run", "--port", "80"]
    user: "1000:1000"
    working_dir: /app
    cap_add: [NET_ADMIN, CAP_SYS_TIME]
"""
        cfg = service(convert(text), "app")["config"]

        self.assertEqual(["/bin/sh", "-c"], cfg["command"])
        self.assertEqual(["run", "--port", "80"], cfg["args"])
        self.assertEqual((1000, 1000, "/app"), (cfg["run_as_user"], cfg["run_as_group"], cfg["working_dir"]))
        self.assertEqual(["NET_ADMIN", "SYS_TIME"], cfg["cap_add"])

    def test_resources_keep_reservations_and_enforce_memory_limit(self):
        text = """services:
  app:
    image: app
    deploy:
      replicas: 2
      resources:
        reservations: {cpus: "0.5", memory: 512M}
        limits: {memory: 2G}
"""
        row = service(convert(text), "app")

        self.assertEqual(("500m", "512Mi", 2), (row["config"]["cpu"], row["config"]["memory"], row["config"]["replicas"]))
        self.assertEqual("2048Mi", row["config"]["memory_limit"])
        self.assertTrue(any("hard maximum" in n["message"] for n in row["notes"]))

    def test_ram_disks_and_shared_memory(self):
        text = "services:\n  app:\n    image: app\n    shm_size: 2gb\n    tmpfs:\n      - /run:size=64m\n"

        volumes = service(convert(text), "app")["config"]["volumes"]
        self.assertIn(("/run", "memory", "64Mi"), [(v["path"], v["kind"], v["size_limit"]) for v in volumes])
        self.assertIn(("/dev/shm", "shm", "2048Mi"), [(v["path"], v["kind"], v["size_limit"]) for v in volumes])

    def test_devices_find_their_hardware_feature(self):
        text = "services:\n  frigate:\n    image: f\n    devices:\n      - /dev/dri/renderD128:/dev/dri/renderD128\n      - /dev/bus/usb:/dev/bus/usb\n"

        self.assertEqual(["igpu", "coral_usb"], service(convert(text), "frigate")["config"]["hardware"])

    def test_a_device_with_no_feature_is_an_error(self):
        report = convert("services:\n  z:\n    image: z\n    devices:\n      - /dev/dri:/dev/dri\n      - /dev/ttyUSB0:/dev/ttyUSB0\n")

        error = service(report, "z")["errors"][0]
        self.assertIn("Hardware features", error["message"])
        self.assertEqual(6, error["line"], "the device's own line, not devices:")

    def test_the_docker_socket_is_refused(self):
        report = convert("services:\n  w:\n    image: w\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n")

        self.assertFalse(report["ok"])
        self.assertEqual(5, service(report, "w")["errors"][0]["line"])

    def test_localtime_is_left_out_and_tz_suggested(self):
        row = service(convert("services:\n  a:\n    image: a\n    volumes:\n      - /etc/localtime:/etc/localtime:ro\n"), "a")

        self.assertEqual([], row["config"]["volumes"])
        self.assertTrue(any("TZ" in w["message"] for w in row["warnings"]))

    def test_build_without_image_is_an_error(self):
        report = convert("services:\n  a:\n    build: .\n")

        self.assertIn("does not build", service(report, "a")["errors"][0]["message"])

    def test_a_dependency_cycle_is_reported(self):
        report = convert("services:\n  a:\n    image: a\n    depends_on: [b]\n  b:\n    image: b\n    depends_on: [a]\n")

        self.assertTrue(any("circle" in e["message"] for e in report["errors"]))

    def test_anchors_carry_shared_settings(self):
        text = """x-env: &env
  TZ: Europe/London
services:
  a:
    image: a
    environment: *env
"""
        self.assertEqual({"TZ": "Europe/London"}, service(convert(text), "a")["config"]["env"])


class VariableTests(unittest.TestCase):
    def test_env_file_lines(self):
        values = compose.parse_variables("# c\nexport A=1\nB='two words'\nC=x # note\nbad line\n")

        self.assertEqual({"A": "1", "B": "two words", "C": "x"}, values)

    def test_dollar_dollar_is_a_literal_dollar(self):
        report = convert("services:\n  app:\n    image: app\n    command: echo $$HOME\n")

        self.assertEqual(["echo", "$HOME"], service(report, "app")["config"]["args"])
        self.assertEqual([], report["variables"]["missing"])

    def test_a_commented_line_is_not_interpolated(self):
        report = convert("services:\n  app:\n    # image: ${NOPE}\n    image: app\n")

        self.assertEqual([], report["variables"]["missing"])
        self.assertEqual([], report["warnings"])


def env_of(report, name):
    return service(report, name)["config"]["env"]


DB = "services:\n  db:\n    image: postgres\n    environment:\n      POSTGRES_PASSWORD: {value}\n"


class ValuesReachTheAppAsWrittenTests(unittest.TestCase):
    """Compose reads the YAML first and fills variables into the values it read (#1754)."""

    def test_a_space_and_hash_in_a_value_is_kept(self):
        report = convert(DB.format(value="${DB_PASSWORD}"), variables_text='DB_PASSWORD="hunter2 #1"\n')

        self.assertEqual({"POSTGRES_PASSWORD": "hunter2 #1"}, env_of(report, "db"))

    def test_a_backslash_inside_double_quotes_is_kept(self):
        report = convert(DB.format(value='"${V}"'), variables_text="V='a\\bc'\n")

        self.assertEqual({"POSTGRES_PASSWORD": "a\\bc"}, env_of(report, "db"))

    def test_a_double_quote_inside_double_quotes_is_kept(self):
        report = convert(DB.format(value='"${V}"'), variables_text="V='a\"b'\n")

        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual({"POSTGRES_PASSWORD": 'a"b'}, env_of(report, "db"))

    def test_values_that_look_like_yaml_are_kept(self):
        for value in ("!Secret9", "&x9", "*x9", "a: b", "[1, 2]", "{x}", "1.50", "0x1F", "~", "- dash"):
            with self.subTest(value=value):
                report = convert(DB.format(value="${P}"), variables_text=f"P='{value}'\n")
                self.assertTrue(report["ok"], report["errors"])
                self.assertEqual({"POSTGRES_PASSWORD": value}, env_of(report, "db"))
                self.assertEqual([], service(report, "db")["warnings"])

    def test_a_value_in_the_list_form_is_kept(self):
        text = "services:\n  db:\n    image: postgres\n    environment:\n      - POSTGRES_PASSWORD=${P}\n"
        report = convert(text, variables_text="P='a: b #c'\n")

        self.assertEqual({"POSTGRES_PASSWORD": "a: b #c"}, env_of(report, "db"))

    def test_a_value_is_filled_into_a_flow_mapping(self):
        text = "services:\n  db:\n    image: postgres\n    environment: {POSTGRES_PASSWORD: ${P}, B: x}\n"
        report = convert(text, variables_text="P=s3cret\n")

        self.assertEqual({"POSTGRES_PASSWORD": "s3cret", "B": "x"}, env_of(report, "db"))

    def test_a_value_used_twice_through_an_anchor_is_filled_once_each(self):
        text = ("x-env: &env\n  A: ${P}\n  B: $${P}\nservices:\n  a:\n    image: a\n    environment: *env\n"
                "  b:\n    image: b\n    environment: *env\n")
        report = convert(text, variables_text="P=one\n")

        self.assertEqual({"A": "one", "B": "${P}"}, env_of(report, "a"))
        self.assertEqual({"A": "one", "B": "${P}"}, env_of(report, "b"))

    def test_a_missing_variable_in_a_list_item_is_named_with_its_line(self):
        report = convert("services:\n  app:\n    image: app\n    command:\n      - run\n      - ${MODE}\n")

        self.assertEqual(["MODE"], report["variables"]["missing"])
        self.assertEqual([6], [w["line"] for w in report["warnings"]])

    def test_a_key_is_not_filled_in_as_compose_leaves_keys(self):
        text = "services:\n  app:\n    image: app\n    environment:\n      ${K}: v\n"
        report = convert(text, variables_text="K=NAME\n")

        self.assertEqual({"${K}": "v"}, env_of(report, "app"))

    def test_a_filled_in_false_is_not_privileged(self):
        text = "services:\n  app:\n    image: app\n    privileged: ${PRIV}\n"

        self.assertNotIn("privileged", service(convert(text, variables_text="PRIV=false\n"), "app")["config"])
        self.assertTrue(service(convert(text, variables_text="PRIV=true\n"), "app")["config"]["privileged"])

    def test_a_yes_no_setting_takes_only_what_compose_takes(self):
        text = "services:\n  app:\n    image: app\n    privileged: ${PRIV}\n"

        self.assertTrue(service(convert(text, variables_text="PRIV=yes\n"), "app")["config"]["privileged"])
        row = service(convert(text, variables_text="PRIV=maybe\n"), "app")
        self.assertNotIn("privileged", row["config"])
        self.assertIn('privileged "maybe" is not true or false', [e["message"] for e in row["errors"]])

    def test_an_unset_replica_count_says_so(self):
        text = "services:\n  app:\n    image: app\n    deploy:\n      replicas: ${N}\n"
        row = service(convert(text), "app")

        self.assertIn('replicas "" is not a whole number', [e["message"] for e in row["errors"]])

    def test_braces_in_a_default_are_counted_as_compose_counts_them(self):
        text = "services:\n  app:\n    image: app\n    environment:\n      J: ${A:-{\"k\":1}}\n"

        self.assertEqual("x", env_of(convert(text, variables_text="A=x\n"), "app")["J"])
        self.assertEqual('{"k":1}', env_of(convert(text), "app")["J"])

    def test_numbers_filled_in_still_read_as_numbers(self):
        text = ("services:\n  app:\n    image: app\n    ports:\n      - ${PORT}:80\n"
                "    deploy:\n      replicas: ${N}\n")
        cfg = service(convert(text, variables_text="PORT=8080\nN=2\n"), "app")["config"]

        self.assertEqual((8080, 80, 2), (cfg["ports"][0]["host"], cfg["ports"][0]["container"], cfg["replicas"]))


class NestedVariableTests(unittest.TestCase):
    TEXT = "services:\n  db:\n    image: postgres:${PG:-${DEFAULT_TAG}}\n"

    def test_an_unset_variable_takes_the_inner_variable(self):
        report = convert(self.TEXT, variables_text="DEFAULT_TAG=15\n")

        self.assertEqual("postgres:15", service(report, "db")["config"]["image"])

    def test_a_set_variable_wins_with_no_stray_brace(self):
        report = convert(self.TEXT, variables_text="PG=16\nDEFAULT_TAG=15\n")

        self.assertEqual("postgres:16", service(report, "db")["config"]["image"])
        self.assertEqual([], report["variables"]["missing"], "the unused default is not read")

    def test_nesting_in_the_alternative_and_the_message(self):
        text = ("services:\n  app:\n    image: app\n    environment:\n      A: ${X:+on-${Y:-y}}\n"
                "      B: ${Z:?set Z or ${Y}}\n")
        report = convert(text, variables_text="X=1\nY=why\n")

        self.assertEqual("on-why", env_of(report, "app")["A"])
        self.assertIn("set Z or why", report["errors"][0]["message"])


class EnvFileTests(unittest.TestCase):
    """The Variables box reads lines the way Compose reads a .env file (#1754)."""

    def test_a_quoted_value_with_a_comment_after_it_loses_its_quotes(self):
        values = compose.parse_variables('DB_PASSWORD="s3cret" # rotated monthly\nB=\'x\'  # note\n')

        self.assertEqual({"DB_PASSWORD": "s3cret", "B": "x"}, values)

    def test_double_quotes_turn_escapes_into_characters(self):
        values = compose.parse_variables('A="one\\ntwo\\tthree \\"q\\" \\\\ \\$HOME"\n')

        self.assertEqual({"A": 'one\ntwo\tthree "q" \\ $HOME'}, values)

    def test_single_quotes_are_literal(self):
        values = compose.parse_variables("A='one\\ntwo ${B} # not a comment'\nB=b\n")

        self.assertEqual("one\\ntwo ${B} # not a comment", values["A"])

    def test_a_quoted_value_can_run_over_lines(self):
        values = compose.parse_variables('KEY="-----BEGIN-----\nabc\n-----END-----"\nNEXT=1\n')

        self.assertEqual({"KEY": "-----BEGIN-----\nabc\n-----END-----", "NEXT": "1"}, values)

    def test_a_value_over_lines_keeps_the_spaces_at_the_end_of_its_first_line(self):
        values = compose.parse_variables('KEY="one  \r\ntwo"\r\nNEXT=1\r\n')

        self.assertEqual({"KEY": "one  \ntwo", "NEXT": "1"}, values)

    def test_an_octal_escape_past_a_byte_is_kept_as_written(self):
        self.assertEqual({"A": "S\\0777"}, compose.parse_variables('A="\\0123\\0777"\n'))

    def test_a_variable_is_filled_from_the_lines_above(self):
        values = compose.parse_variables('BASE=/srv\nDATA=${BASE}/data\nLOG="${BASE}/log"\nRAW=\'${BASE}\'\n')

        self.assertEqual(("/srv/data", "/srv/log", "${BASE}"), (values["DATA"], values["LOG"], values["RAW"]))

    def test_a_filled_variable_reaches_the_app(self):
        text = "services:\n  app:\n    image: app\n    environment:\n      DATA: ${DATA}\n"
        report = convert(text, variables_text="BASE=/srv\nDATA=${BASE}/data\n")

        self.assertEqual({"DATA": "/srv/data"}, env_of(report, "app"))

    def test_a_variable_with_nothing_above_it_is_said(self):
        report = convert("services:\n  app:\n    image: app\n", variables_text="DATA=${BASE}/data\n")

        self.assertTrue(any("BASE" in w["message"] and "Variables line 1" in w["message"]
                            for w in report["warnings"]), report["warnings"])


class HostFolderTests(unittest.TestCase):
    """A host folder becomes one volume, however many services bind it (#1754)."""

    STACK = "services:\n" + "".join(f"  {n}:\n    image: {n}\n    volumes:\n      - /data:/data\n      - ./{n}:/config\n"
                                    for n in ("sonarr", "radarr", "qbittorrent"))

    def test_a_folder_several_services_bind_is_one_shared_volume_named_for_the_stack(self):
        report = convert("name: arr\n" + self.STACK)

        for name in ("sonarr", "radarr", "qbittorrent"):
            data = next(v for v in service(report, name)["config"]["volumes"] if v["path"] == "/data")
            self.assertEqual(("arr-data", "new-rwx", "ReadWriteMany", True),
                             (data["source"], data["kind"], data["access_mode"], data["create"]))
        self.assertTrue(report["ok"])

    def test_with_no_stack_name_a_shared_folder_takes_its_first_services_name(self):
        report = convert(self.STACK)

        self.assertEqual({"sonarr-data"}, {v["source"] for name in ("sonarr", "radarr", "qbittorrent")
                                           for v in service(report, name)["config"]["volumes"] if v["path"] == "/data"})

    def test_an_existing_shared_volume_is_not_called_new_and_must_already_be_shared(self):
        report = convert("name: arr\n" + self.STACK, existing_claims={"arr-data"})

        row = service(report, "radarr")
        data = next(v for v in row["config"]["volumes"] if v["path"] == "/data")
        self.assertEqual(("existing", False), (data["kind"], data["create"]))
        self.assertFalse(any("created as shared" in n["message"] for n in row["notes"]), row["notes"])
        self.assertTrue(any("arr-data already exists" in w["message"] and "must already be shared (RWX) storage"
                            in w["message"] for w in row["warnings"]), row["warnings"])

    def test_a_folder_one_service_binds_keeps_its_name(self):
        report = convert(self.STACK)

        config = next(v for v in service(report, "sonarr")["config"]["volumes"] if v["path"] == "/config")
        self.assertEqual(("sonarr-sonarr", "new-rwo"), (config["source"], config["kind"]))

    def test_two_folders_with_one_name_get_two_volumes(self):
        text = "services:\n  app:\n    image: a\n    volumes:\n      - /mnt/disk1/media:/media1\n      - /mnt/disk2/media:/media2\n"
        volumes = service(convert(text), "app")["config"]["volumes"]

        self.assertEqual([("app-media", "/media1"), ("app-media-2", "/media2")],
                         [(v["source"], v["path"]) for v in volumes])

    def test_a_shared_folder_does_not_take_a_named_volumes_name(self):
        text = ("name: s\nservices:\n  a:\n    image: a\n    volumes:\n      - s-data:/named\n      - /srv/data:/data\n"
                "  b:\n    image: b\n    volumes:\n      - /srv/data:/data\nvolumes:\n  s-data:\n")
        report = convert(text)

        a = {v["path"]: v["source"] for v in service(report, "a")["config"]["volumes"]}
        b = {v["path"]: v["source"] for v in service(report, "b")["config"]["volumes"]}
        self.assertEqual(("s-data", "s-data-2", "s-data-2"), (a["/named"], a["/data"], b["/data"]))

    def test_the_same_folder_written_two_ways_is_one_volume(self):
        text = "services:\n  a:\n    image: a\n    volumes:\n      - ./data/:/data\n  b:\n    image: b\n    volumes:\n      - ./data:/data\n"
        report = convert(text)

        self.assertEqual(["a-data", "a-data"], [service(report, n)["config"]["volumes"][0]["source"] for n in ("a", "b")])

    def test_an_existing_volume_is_said_as_a_warning(self):
        text = "services:\n  app:\n    image: a\n    volumes:\n      - ./config:/config\n"
        row = service(convert(text, existing_claims={"app-config"}), "app")

        self.assertEqual(("existing", False), (row["config"]["volumes"][0]["kind"], row["config"]["volumes"][0]["create"]))
        self.assertIn("./config uses the existing volume app-config and what is already on it",
                      [w["message"].rstrip(".") for w in row["warnings"]])
        self.assertFalse(any("becomes the new volume" in n["message"] for n in row["notes"]))

    def test_a_new_volume_still_says_it_is_new(self):
        text = "services:\n  app:\n    image: a\n    volumes:\n      - ./config:/config\n"
        row = service(convert(text), "app")

        self.assertTrue(any("./config becomes the new volume app-config" in n["message"] for n in row["notes"]))
        self.assertFalse(any("existing" in w["message"] for w in row["warnings"]))


class AnonymousVolumeTests(unittest.TestCase):
    def test_a_bind_source_from_an_unset_variable_is_refused(self):
        for item in ("- type: bind\n        source: ${DATA}\n        target: /data", "- ${DATA}:/data"):
            with self.subTest(item=item):
                report = convert(f"services:\n  app:\n    image: a\n    volumes:\n      {item}\n")
                row = service(report, "app")
                self.assertFalse(report["ok"])
                self.assertEqual([], row["config"]["volumes"])
                self.assertTrue(any("source" in e["message"] for e in row["errors"]), row["errors"])

    def test_a_long_form_volume_with_no_source_is_temporary_storage(self):
        text = "services:\n  app:\n    image: a\n    volumes:\n      - type: volume\n        target: /cache\n"
        row = service(convert(text), "app")

        self.assertEqual([{"path": "/cache", "source": "", "kind": "ephemeral", "type": "emptyDir", "read_only": False}],
                         row["config"]["volumes"])
        self.assertEqual([], row["warnings"])
        self.assertTrue(any("/cache has no source" in n["message"] for n in row["notes"]))


class SamePortTwiceTests(unittest.TestCase):
    """80:80 and 8080:80 is one container port reached on two Service ports (#1754)."""

    def build(self, ports):
        import server
        import homestead_deploy_manifests as MANIFESTS
        from unittest import mock
        cfg = {"name": "web", "image": "nginx:1", "namespace": "lab", "ports": ports, "volumes": [],
               "hardware": [], "network_mode": "internal"}
        with mock.patch.object(server.HW, "features", return_value=[]), \
                mock.patch("homestead_vip_registry.registered", return_value=[]):
            return MANIFESTS.build_deployment(cfg)

    def test_one_container_port_and_two_service_ports_with_their_own_names(self):
        ports = service(convert("services:\n  web:\n    image: nginx\n    ports:\n      - 80:80\n      - 8080:80\n"),
                        "web")["config"]["ports"]
        deployment, svc = self.build(ports)

        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual([{"containerPort": 80, "name": "p80-tcp", "protocol": "TCP"}], container["ports"])
        self.assertEqual([("p80-tcp", 80, 80), ("p8080-tcp", 8080, 80)],
                         [(p["name"], p["port"], p["targetPort"]) for p in svc["spec"]["ports"]])

    def test_a_renamed_port_does_not_take_a_name_already_used(self):
        ports = service(convert("services:\n  web:\n    image: nginx\n    ports:\n      - 9000:8080\n      - 80:80\n"
                                "      - 8080:80\n"), "web")["config"]["ports"]
        _, svc = self.build(ports)

        names = [p["name"] for p in svc["spec"]["ports"]]
        self.assertEqual(len(names), len(set(names)), names)
        self.assertEqual(["p8080-tcp", "p80-tcp"], names[:2], "names that were unique stay the same")

    def test_ports_that_differ_keep_todays_names(self):
        deployment, svc = self.build([{"container": 80, "host": 8080, "protocol": "TCP", "expose": True},
                                      {"container": 443, "host": 8443, "protocol": "TCP", "expose": True}])

        self.assertEqual(["p80-tcp", "p443-tcp"], [p["name"] for p in svc["spec"]["ports"]])
        self.assertEqual(["p80-tcp", "p443-tcp"],
                         [p["name"] for p in deployment["spec"]["template"]["spec"]["containers"][0]["ports"]])


class SizeTests(unittest.TestCase):
    def test_memory(self):
        self.assertEqual([512, 1024, 1536, 256, 2048],
                         [compose.memory_mib(v) for v in ("512m", "1g", "1.5G", 268435456, "2gb")])

    def test_cpus(self):
        self.assertEqual(["500m", "2000m"], [compose.cpu_millis(v) for v in ("0.5", 2)])


if __name__ == "__main__":
    unittest.main()
