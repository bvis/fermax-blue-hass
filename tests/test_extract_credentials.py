"""Tests for the credential extraction script."""

import base64
import json
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote_plus

import pytest


@pytest.fixture
def script_module():
    """Import the extraction script as a module."""
    sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
    import extract_credentials

    yield extract_credentials
    sys.path.pop(0)


@pytest.fixture
def fake_apk(tmp_path: Path) -> Path:
    """Create a minimal fake APK with embedded credential strings."""
    apk_path = tmp_path / "test.apk"

    # Build a fake resources.arsc with recognizable strings
    strings = [
        b"AIza" + b"X" * 35,  # 39 chars (AIza + 35)
        b"1:123456789012:android:abcdef1234567890",
        b"123456789012",
        b"test-fermax-project",
        b"com.fermax.blue.app",
        b"https://oauth-pro-duoxme.fermax.io",
        b"https://pro-duoxme.fermax.io",
        b"Basic " + b"A" * 60,
    ]
    arsc_content = b"\x00" * 50
    for s in strings:
        arsc_content += b"\x00\x00" + s + b"\x00\x00"
    arsc_content += b"\x00" * 50

    with zipfile.ZipFile(apk_path, "w") as zf:
        zf.writestr("resources.arsc", arsc_content)
        zf.writestr("classes.dex", b"")

    return apk_path


@pytest.fixture
def fake_sources(tmp_path: Path) -> Path:
    """Create a minimal app sources directory with Java source."""
    src = tmp_path / "sources" / "com" / "fermax" / "blue"
    src.mkdir(parents=True)

    (src / "Urls.java").write_text(
        'String url = "https://oauth-pro-duoxme.fermax.io";\n'
        'String base = "https://pro-duoxme.fermax.io";\n'
    )
    (src / "Auth.java").write_text(
        'String auth = "Basic ' + "B" * 60 + '";\nString pkg = "com.fermax.blue.app";\n'
    )

    return tmp_path


def _java_byte_list(data: bytes) -> str:
    """Return Java signed byte literals for encrypted test data."""
    return ", ".join(str(value if value < 128 else value - 256) for value in data)


def _encrypt_oauth_test_value(value: str) -> str:
    """Encrypt a test value like OAuthUtils does in the Android app."""
    pytest.importorskip("cryptography.hazmat.primitives.ciphers")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    aes_key = bytes(
        key_part & 0xFF
        for key_part in (
            98,
            52,
            -29,
            -31,
            -105,
            -10,
            106,
            7,
            87,
            -117,
            -24,
            31,
            -102,
            -36,
            -102,
            -87,
        )
    )
    data = value.encode()
    padding_length = 16 - (len(data) % 16)
    padded = data + bytes([padding_length]) * padding_length
    encryptor = Cipher(algorithms.AES(aes_key), modes.ECB()).encryptor()
    return _java_byte_list(encryptor.update(padded) + encryptor.finalize())


@pytest.fixture
def fake_oauth_sources(tmp_path: Path) -> Path:
    """Create app sources with OAuth arrays and an unrelated tracing Basic header."""
    utils = tmp_path / "sources" / "com" / "fermax" / "blue" / "app" / "core" / "utils"
    remoteconfig = (
        tmp_path / "sources" / "com" / "fermax" / "blue" / "app" / "data" / "remoteconfig"
    )
    tracing = tmp_path / "sources" / "com" / "fermax" / "blue" / "app" / "tracing"
    utils.mkdir(parents=True)
    remoteconfig.mkdir(parents=True)
    tracing.mkdir(parents=True)

    aes_key = "98, 52, -29, -31, -105, -10, 106, 7, 87, -117, -24, 31, -102, -36, -102, -87"
    (utils / "OAuthUtils.java").write_text(
        f"""
public final class OAuthUtils {{
    public final String decrypt(Byte[] value) {{
        SecretKeySpec secretKeySpec = new SecretKeySpec(new byte[]{{{aes_key}}}, "AES");
        return "";
    }}
}}
"""
    )
    (remoteconfig / "Urls.java").write_text(
        f"""
public final class Urls {{
    public final Byte[] clientId() {{
        return new Byte[]{{{_encrypt_oauth_test_value("dev-client")}}};
        return new Byte[]{{{_encrypt_oauth_test_value("prod client/id")}}};
    }}
    public final Byte[] clientSecret() {{
        return new Byte[]{{{_encrypt_oauth_test_value("dev-secret")}}};
        return new Byte[]{{{_encrypt_oauth_test_value("prod secret:with/slash")}}};
    }}
    public final String authUrl() {{
        return "https://oauth-pro-duoxme.fermax.io";
    }}
    public final String baseUrl() {{
        return "https://pro-duoxme.fermax.io";
    }}
}}
"""
    )
    (tracing / "TraceManagerOtelImpl.java").write_text(
        'String endpoint = "/monitoring/v1/traces";\nString auth = "Basic ' + "C" * 60 + '";\n'
    )

    return tmp_path


@pytest.fixture
def fake_buildconfig_sources(tmp_path: Path) -> Path:
    """App sources in the 4.3.4 layout: plaintext OAuth constants in BuildConfig."""
    app = tmp_path / "sources" / "com" / "fermax" / "blue" / "app"
    remoteconfig = (
        tmp_path / "sources" / "com" / "fermax" / "blue" / "app" / "data" / "remoteconfig"
    )
    app.mkdir(parents=True)
    remoteconfig.mkdir(parents=True)

    (app / "BuildConfig.java").write_text(
        "public final class BuildConfig {\n"
        "    public static final boolean DEBUG = false;\n"
        '    public static final String APPLICATION_ID = "com.fermax.blue.app";\n'
        '    public static final String BUILD_TYPE = "release";\n'
        '    public static final String OAUTH_CLIENT_ID = "blue-app-prod";\n'
        '    public static final String OAUTH_CLIENT_SECRET = "s3cr3t/value:x";\n'
        '    public static final String TRACING_BASIC_AUTH = "Basic ' + "C" * 60 + '";\n'
        '    public static final String VERSION_NAME = "4.3.4";\n'
        "}\n"
    )
    (remoteconfig / "Urls.java").write_text(
        "public final class Urls {\n"
        '    public final String authUrl() { return "https://oauth-pro-duoxme.fermax.io"; }\n'
        '    public final String baseUrl() { return "https://pro-duoxme.fermax.io"; }\n'
        "}\n"
    )

    return tmp_path


class TestExtractFromApk:
    """Test credential extraction from APK files."""

    def test_extracts_firebase_api_key(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["firebase_api_key"] == "AIza" + "X" * 35

    def test_extracts_firebase_app_id(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["firebase_app_id"] == "1:123456789012:android:abcdef1234567890"

    def test_extracts_sender_id_from_app_id(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["firebase_sender_id"] == "123456789012"

    def test_extracts_firebase_project_id(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert "fermax" in creds["firebase_project_id"]

    def test_extracts_package_name(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["firebase_package_name"] == "com.fermax.blue.app"

    def test_extracts_fermax_auth_url(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert "oauth" in creds["fermax_auth_url"]
        assert "fermax.io" in creds["fermax_auth_url"]

    def test_extracts_fermax_base_url(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["fermax_base_url"] == "https://pro-duoxme.fermax.io"

    def test_extracts_auth_basic(self, script_module, fake_apk):
        strings = script_module._extract_strings_from_arsc(str(fake_apk))
        creds = script_module._find_credentials(strings)
        assert creds["fermax_auth_basic"].startswith("Basic ")


class TestExtractFromSources:
    """Test credential extraction from app sources directories."""

    def test_extracts_urls(self, script_module, fake_sources):
        strings = script_module._search_sources_dir(str(fake_sources))
        creds = script_module._find_credentials(strings)
        assert "oauth" in creds["fermax_auth_url"]
        assert creds["fermax_base_url"] == "https://pro-duoxme.fermax.io"

    def test_extracts_auth_basic(self, script_module, fake_sources):
        strings = script_module._search_sources_dir(str(fake_sources))
        creds = script_module._find_credentials(strings)
        assert creds["fermax_auth_basic"].startswith("Basic ")

    def test_extracts_package_name(self, script_module, fake_sources):
        strings = script_module._search_sources_dir(str(fake_sources))
        creds = script_module._find_credentials(strings)
        assert creds["firebase_package_name"] == "com.fermax.blue.app"

    def test_ignores_monitoring_basic_headers(self, script_module, fake_oauth_sources):
        strings = script_module._search_sources_dir(str(fake_oauth_sources))
        creds = script_module._find_credentials(strings)
        assert creds["fermax_auth_basic"] == ""

    def test_generates_oauth_basic_from_oauth_utils_urls(self, script_module, fake_oauth_sources):
        candidates = script_module._extract_oauth_candidates_from_source(str(fake_oauth_sources))
        selected = script_module._select_oauth_candidate(candidates)

        expected_payload = f"{quote_plus('prod client/id')}:{quote_plus('prod secret:with/slash')}"
        expected_basic = "Basic " + base64.b64encode(expected_payload.encode()).decode()

        assert [candidate.label for candidate in candidates] == ["environment 1", "production"]
        assert selected.auth_basic == expected_basic
        assert selected.auth_url == "https://oauth-pro-duoxme.fermax.io/oauth/token"
        assert selected.base_url == "https://pro-duoxme.fermax.io"


class TestBuildConfigOAuth:
    """OAuth credentials stored in plain text in BuildConfig (APK 4.3.4+)."""

    def test_generates_oauth_basic_from_build_config(self, script_module, fake_buildconfig_sources):
        candidates = script_module._extract_oauth_candidates_from_source(
            str(fake_buildconfig_sources)
        )
        selected = script_module._select_oauth_candidate(candidates)

        expected_payload = f"{quote_plus('blue-app-prod')}:{quote_plus('s3cr3t/value:x')}"
        expected_basic = "Basic " + base64.b64encode(expected_payload.encode()).decode()

        assert selected is not None
        assert selected.auth_basic == expected_basic
        assert selected.source == "BuildConfig.java"

    def test_urls_still_come_from_urls_source(self, script_module, fake_buildconfig_sources):
        selected = script_module._select_oauth_candidate(
            script_module._extract_oauth_candidates_from_source(str(fake_buildconfig_sources))
        )

        assert selected.auth_url == "https://oauth-pro-duoxme.fermax.io/oauth/token"
        assert selected.base_url == "https://pro-duoxme.fermax.io"

    def test_tracing_basic_auth_is_never_used_as_oauth(
        self, script_module, fake_buildconfig_sources
    ):
        """The telemetry header sits next to the OAuth constants — it must not win."""
        tracing_basic = "Basic " + "C" * 60

        selected = script_module._select_oauth_candidate(
            script_module._extract_oauth_candidates_from_source(str(fake_buildconfig_sources))
        )
        assert selected.auth_basic != tracing_basic

        # ...and the generic literal scan must not surface it either
        strings = script_module._search_sources_dir(str(fake_buildconfig_sources))
        creds = script_module._find_credentials(strings)
        assert creds["fermax_auth_basic"] == ""

    def test_build_config_without_oauth_constants_is_ignored(self, script_module, tmp_path):
        src = tmp_path / "sources" / "com" / "fermax" / "blue" / "app"
        src.mkdir(parents=True)
        (src / "BuildConfig.java").write_text(
            "public final class BuildConfig {\n"
            '    public static final String APPLICATION_ID = "com.fermax.blue.app";\n'
            '    public static final String VERSION_NAME = "4.3.4";\n'
            "}\n"
        )

        assert script_module._extract_oauth_candidates_from_source(str(tmp_path)) == []

    def test_encrypted_layout_wins_when_both_are_present(self, script_module, fake_oauth_sources):
        """A 4.3.0-style APK keeps using the proven encrypted path."""
        app = fake_oauth_sources / "sources" / "com" / "fermax" / "blue" / "app"
        (app / "BuildConfig.java").write_text(
            "public final class BuildConfig {\n"
            '    public static final String OAUTH_CLIENT_ID = "decoy";\n'
            '    public static final String OAUTH_CLIENT_SECRET = "decoy-secret";\n'
            "}\n"
        )

        selected = script_module._select_oauth_candidate(
            script_module._extract_oauth_candidates_from_source(str(fake_oauth_sources))
        )

        expected_payload = f"{quote_plus('prod client/id')}:{quote_plus('prod secret:with/slash')}"
        assert (
            selected.auth_basic == "Basic " + base64.b64encode(expected_payload.encode()).decode()
        )
        assert selected.source == "OAuthUtils.java + Urls.java"

    def test_picks_the_build_config_carrying_the_oauth_constants(self, script_module, tmp_path):
        """Library modules ship their own BuildConfig.java; only one has the credentials."""
        base = tmp_path / "sources"
        lib = base / "androidx" / "core"
        app = base / "com" / "fermax" / "blue" / "app"
        lib.mkdir(parents=True)
        app.mkdir(parents=True)

        (lib / "BuildConfig.java").write_text(
            "public final class BuildConfig {\n"
            '    public static final String LIBRARY_PACKAGE_NAME = "androidx.core";\n'
            "}\n"
        )
        (app / "BuildConfig.java").write_text(
            "public final class BuildConfig {\n"
            '    public static final String OAUTH_CLIENT_ID = "real-id";\n'
            '    public static final String OAUTH_CLIENT_SECRET = "real-secret";\n'
            "}\n"
        )

        selected = script_module._select_oauth_candidate(
            script_module._extract_oauth_candidates_from_source(str(tmp_path))
        )

        expected_payload = f"{quote_plus('real-id')}:{quote_plus('real-secret')}"
        assert (
            selected.auth_basic == "Basic " + base64.b64encode(expected_payload.encode()).decode()
        )


class TestManualAuthBasic:
    """Build fermax_auth_basic directly from the two OAuth values."""

    def test_returns_none_when_no_oauth_flags(self, script_module):
        assert script_module._auth_basic_from_args(["some.apk"]) is None

    def test_builds_header_from_both_flags(self, script_module):
        header = script_module._auth_basic_from_args(
            ["--client-id", "blue-app-prod", "--client-secret", "s3cr3t"]
        )
        expected_payload = f"{quote_plus('blue-app-prod')}:{quote_plus('s3cr3t')}"
        assert header == "Basic " + base64.b64encode(expected_payload.encode()).decode()

    def test_supports_equals_syntax(self, script_module):
        header = script_module._auth_basic_from_args(
            ["--client-id=blue-app-prod", "--client-secret=s3cr3t"]
        )
        expected_payload = f"{quote_plus('blue-app-prod')}:{quote_plus('s3cr3t')}"
        assert header == "Basic " + base64.b64encode(expected_payload.encode()).decode()

    def test_url_encodes_special_characters(self, script_module):
        header = script_module._auth_basic_from_args(
            ["--client-id", "id/with space", "--client-secret", "secret:with/slash"]
        )
        expected_payload = f"{quote_plus('id/with space')}:{quote_plus('secret:with/slash')}"
        assert header == "Basic " + base64.b64encode(expected_payload.encode()).decode()

    def test_raises_when_only_one_flag_given(self, script_module):
        with pytest.raises(ValueError, match="both"):
            script_module._auth_basic_from_args(["--client-id", "blue-app-prod"])

    def test_raises_when_value_is_empty(self, script_module):
        with pytest.raises(ValueError, match="empty"):
            script_module._auth_basic_from_args(["--client-id", "id", "--client-secret", ""])


class TestGoogleServicesJson:
    """Test google-services.json parsing."""

    def test_parses_google_services(self, script_module, tmp_path):
        gs = {
            "project_info": {
                "project_number": "123456789",
                "project_id": "my-project",
            },
            "client": [
                {
                    "client_info": {
                        "mobilesdk_app_id": "1:123:android:abc",
                        "android_client_info": {"package_name": "com.test.app"},
                    },
                    "api_key": [{"current_key": "AIzaTestKey"}],
                }
            ],
        }
        result = script_module._parse_google_services(gs)
        assert result["firebase_api_key"] == "AIzaTestKey"
        assert result["firebase_sender_id"] == "123456789"
        assert result["firebase_app_id"] == "1:123:android:abc"
        assert result["firebase_project_id"] == "my-project"
        assert result["firebase_package_name"] == "com.test.app"

    def test_google_services_in_apk(self, script_module, tmp_path):
        gs = {
            "project_info": {"project_number": "999", "project_id": "proj"},
            "client": [
                {
                    "client_info": {
                        "mobilesdk_app_id": "1:999:android:fff",
                        "android_client_info": {"package_name": "com.x.y"},
                    },
                    "api_key": [{"current_key": "AIzaFromJson"}],
                }
            ],
        }
        apk_path = tmp_path / "gs.apk"
        with zipfile.ZipFile(apk_path, "w") as zf:
            zf.writestr("res/google-services.json", json.dumps(gs))
            zf.writestr("resources.arsc", b"\x00" * 100)

        result = script_module._search_google_services_json(str(apk_path))
        assert result["firebase_api_key"] == "AIzaFromJson"


class TestPatternMatching:
    """Test credential pattern matching edge cases."""

    def test_derives_auth_url_from_base(self, script_module):
        strings = ["https://pro-duoxme.fermax.io"]
        creds = script_module._find_credentials(strings)
        assert creds["fermax_auth_url"] == ("https://oauth-pro-duoxme.fermax.io/oauth/token")

    def test_derives_sender_id_from_app_id(self, script_module):
        strings = ["1:999888777666:android:aabbccddee"]
        creds = script_module._find_credentials(strings)
        assert creds["firebase_sender_id"] == "999888777666"

    def test_ignores_signaling_url_as_base(self, script_module):
        strings = [
            "http://signaling-pro-duoxme.fermax.io",
            "https://pro-duoxme.fermax.io",
        ]
        creds = script_module._find_credentials(strings)
        assert creds["fermax_base_url"] == "https://pro-duoxme.fermax.io"

    def test_empty_input(self, script_module):
        creds = script_module._find_credentials([])
        assert all(v == "" for v in creds.values())


class TestUrlsFileSelection:
    """Several modules can ship a Urls.java; only one carries the OAuth methods."""

    def test_picks_the_urls_file_carrying_the_oauth_methods(
        self, script_module, fake_oauth_sources, monkeypatch
    ):
        decoy = fake_oauth_sources / "sources" / "androidx" / "webkit"
        decoy.mkdir(parents=True)
        (decoy / "Urls.java").write_text(
            "public final class Urls {\n"
            '    public static final String DOCS = "https://developer.android.com";\n'
            "}\n"
        )

        # Walk order is filesystem-dependent: force the decoy to be found first so
        # the test fails on any implementation that just takes the first match.
        original_rglob = Path.rglob

        def decoy_first(self: Path, pattern: str, *args, **kwargs):
            matches = original_rglob(self, pattern, *args, **kwargs)
            return iter(sorted(matches, key=lambda match: "remoteconfig" in match.parts))

        monkeypatch.setattr(Path, "rglob", decoy_first)

        selected = script_module._select_oauth_candidate(
            script_module._extract_oauth_candidates_from_source(str(fake_oauth_sources))
        )

        expected_payload = f"{quote_plus('prod client/id')}:{quote_plus('prod secret:with/slash')}"
        assert selected is not None
        assert (
            selected.auth_basic == "Basic " + base64.b64encode(expected_payload.encode()).decode()
        )
        assert selected.auth_url == "https://oauth-pro-duoxme.fermax.io/oauth/token"

    def test_falls_back_to_the_only_urls_file_when_none_declares_the_methods(
        self, script_module, fake_sources
    ):
        """URLs still come from Urls.java even on layouts without the OAuth methods."""
        content = script_module._read_urls_source(fake_sources)

        assert "oauth-pro-duoxme.fermax.io" in content


class TestOAuthDiagnostics:
    """A failed extraction must say what was found, not just that it failed."""

    def test_reports_a_missing_oauth_utils(self, script_module, tmp_path):
        src = tmp_path / "sources" / "com" / "fermax" / "blue"
        src.mkdir(parents=True)
        (src / "Urls.java").write_text(
            'public final class Urls {\n    String url = "https://pro-duoxme.fermax.io";\n}\n'
        )

        lines = script_module._oauth_source_diagnostics(str(tmp_path))

        assert any("Urls.java: 1 found" in line for line in lines)
        assert any("OAuthUtils.java: none found" in line for line in lines)
        assert any("BuildConfig.java: none" in line for line in lines)

    def test_reports_urls_without_the_oauth_methods(self, script_module, tmp_path):
        src = tmp_path / "sources" / "com" / "fermax" / "blue"
        src.mkdir(parents=True)
        (src / "Urls.java").write_text("public final class Urls {\n}\n")
        (src / "OAuthUtils.java").write_text("public final class OAuthUtils {\n}\n")

        lines = script_module._oauth_source_diagnostics(str(tmp_path))

        assert any("0 with clientId()/clientSecret()" in line for line in lines)
        assert any("AES key: not found" in line for line in lines)

    def test_reports_a_healthy_encrypted_layout(self, script_module, fake_oauth_sources):
        lines = script_module._oauth_source_diagnostics(str(fake_oauth_sources))

        assert any("1 with clientId()/clientSecret()" in line for line in lines)
        assert any("AES key: found" in line for line in lines)


class TestUnverifiedAuthBasic:
    """A Basic literal found by the generic scan is not an OAuth credential."""

    def test_generic_scan_header_is_reported_but_not_saved(
        self, script_module, fake_apk, tmp_path, monkeypatch, capsys
    ):
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        monkeypatch.chdir(out_dir)
        monkeypatch.setattr(sys, "argv", ["extract_credentials.py", str(fake_apk)])

        script_module.main()

        out = capsys.readouterr().out
        saved = json.loads((out_dir / "credentials.json").read_text())

        assert saved["fermax_auth_basic"] == ""
        assert "MISSING fermax_auth_basic" in out
        assert "IGNORED" in out

    def test_source_backed_header_is_saved(
        self, script_module, fake_oauth_sources, monkeypatch, capsys
    ):
        out_dir = fake_oauth_sources / "out"
        out_dir.mkdir()
        monkeypatch.chdir(out_dir)
        monkeypatch.setattr(sys, "argv", ["extract_credentials.py", str(fake_oauth_sources)])

        script_module.main()

        out = capsys.readouterr().out
        saved = json.loads((out_dir / "credentials.json").read_text())

        assert saved["fermax_auth_basic"].startswith("Basic ")
        assert "IGNORED" not in out
        assert "OAuthUtils.java + Urls.java" in out


def _uleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _dex(classes: dict[str, list[tuple[str, object]]]) -> bytes:
    """Build a minimal DEX whose classes declare static fields with constant values.

    A value is a str (string constant), an int (4-byte int constant) or None
    (null), enough to exercise the reader's skipping of non-string values.
    """
    names = sorted({n for fields in classes.values() for n, _ in fields} | set(classes))
    names += sorted({v for fields in classes.values() for _, v in fields if isinstance(v, str)})
    strings = list(dict.fromkeys(names))
    sidx = {s: i for i, s in enumerate(strings)}
    class_names = list(classes)
    fields = [(c, n) for c in class_names for n, _ in classes[c]]

    header_size = 0x70
    string_ids_off = header_size
    field_ids_off = string_ids_off + 4 * len(strings)
    class_defs_off = field_ids_off + 8 * len(fields)
    data = bytearray()
    data_off = class_defs_off + 32 * len(class_names)

    string_offs = []
    for s in strings:
        string_offs.append(data_off + len(data))
        data += _uleb(len(s)) + s.encode() + b"\x00"

    class_defs = bytearray()
    field_index = 0
    for ci, cname in enumerate(class_names):
        cdata_off = data_off + len(data)
        data += _uleb(len(classes[cname])) + _uleb(0) + _uleb(0) + _uleb(0)
        for fi in range(len(classes[cname])):
            data += _uleb(field_index if fi == 0 else 1) + _uleb(0x19)
            field_index += 1
        values_off = data_off + len(data)
        data += _uleb(len(classes[cname]))
        for _, value in classes[cname]:
            if value is None:
                data += bytes([0x1E])
            elif isinstance(value, int):
                data += bytes([(3 << 5) | 0x04]) + value.to_bytes(4, "little")
            else:
                data += bytes([(3 << 5) | 0x17]) + sidx[value].to_bytes(4, "little")
        class_defs += ci.to_bytes(4, "little") + b"\x00" * 20
        class_defs += cdata_off.to_bytes(4, "little") + values_off.to_bytes(4, "little")

    field_ids = bytearray()
    for cname, fname in fields:
        field_ids += class_names.index(cname).to_bytes(2, "little") + b"\x00\x00"
        field_ids += sidx[fname].to_bytes(4, "little")

    header = bytearray(b"dex\n035\x00" + b"\x00" * (header_size - 8))
    for off, value in (
        (0x38, len(strings)),
        (0x3C, string_ids_off),
        (0x50, len(fields)),
        (0x54, field_ids_off),
        (0x60, len(class_names)),
        (0x64, class_defs_off),
    ):
        header[off : off + 4] = value.to_bytes(4, "little")
    ids = b"".join(o.to_bytes(4, "little") for o in string_offs)
    return bytes(header) + ids + bytes(field_ids) + bytes(class_defs) + bytes(data)


APP_CLASSES = {
    "Lcom/other/lib/BuildConfig;": [("OAUTH_CLIENT_ID", "lib-id")],
    "Lcom/fermax/blue/app/BuildConfig;": [
        ("DEBUG", None),
        ("VERSION_CODE", 772),
        ("OAUTH_CLIENT_ID", "client id"),
        ("OAUTH_CLIENT_SECRET", "s3cr+t"),
        ("TRACING_BASIC_AUTH", "Basic " + "T" * 60),
    ],
}


class TestOAuthFromPackage:
    """Login values read straight from the app package (app 4.3.4+)."""

    def test_reads_both_constants_from_the_class_declaring_them(self, script_module):
        values = script_module._dex_static_strings(
            _dex(APP_CLASSES), ("OAUTH_CLIENT_ID", "OAUTH_CLIENT_SECRET")
        )
        assert values == {"OAUTH_CLIENT_ID": "client id", "OAUTH_CLIENT_SECRET": "s3cr+t"}

    def test_no_class_with_both_constants(self, script_module):
        lib_only = {"Lcom/other/lib/BuildConfig;": APP_CLASSES["Lcom/other/lib/BuildConfig;"]}
        assert script_module._dex_static_strings(_dex(lib_only), ("OAUTH_CLIENT_ID", "X")) == {}

    def test_not_a_dex(self, script_module):
        assert script_module._dex_static_strings(b"garbage", ("A",)) == {}

    def test_apk_and_xapk(self, script_module, tmp_path: Path):
        apk = tmp_path / "app.apk"
        with zipfile.ZipFile(apk, "w") as zf:
            zf.writestr("classes.dex", _dex({"Lx;": [("A", "a")]}))
            zf.writestr("classes2.dex", _dex(APP_CLASSES))
        split = tmp_path / "split.apk"
        with zipfile.ZipFile(split, "w") as zf:
            zf.writestr("resources.arsc", b"x" * (apk.stat().st_size * 2))
        xapk = tmp_path / "app.xapk"
        with zipfile.ZipFile(xapk, "w") as zf:
            zf.write(split, "config.xxhdpi.apk")
            zf.write(apk, "com.fermax.blue.app.apk")
        expected = ("client id", "s3cr+t")
        assert script_module._extract_oauth_from_package(str(apk)) == expected
        assert script_module._extract_oauth_from_package(str(xapk)) == expected

    def test_main_builds_the_header_from_the_package(
        self, script_module, tmp_path: Path, monkeypatch, capsys
    ):
        apk = tmp_path / "app.apk"
        with zipfile.ZipFile(apk, "w") as zf:
            zf.writestr("resources.arsc", b"\x00https://pro-duoxme.fermax.io\x00")
            zf.writestr("classes.dex", _dex(APP_CLASSES))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["extract", str(apk)])
        script_module.main()
        creds = json.loads((tmp_path / "credentials.json").read_text())
        token = base64.b64encode(f"{quote_plus('client id')}:{quote_plus('s3cr+t')}".encode())
        assert creds["fermax_auth_basic"] == f"Basic {token.decode()}"
        assert "from the app package" in capsys.readouterr().out

    def test_main_falls_back_to_the_package_when_sources_give_nothing(
        self, script_module, tmp_path: Path, monkeypatch
    ):
        apk = tmp_path / "app.apk"
        with zipfile.ZipFile(apk, "w") as zf:
            zf.writestr("classes.dex", _dex(APP_CLASSES))
        (tmp_path / "app" / "sources").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["extract", str(apk)])
        script_module.main()
        creds = json.loads((tmp_path / "credentials.json").read_text())
        token = base64.b64encode(f"{quote_plus('client id')}:{quote_plus('s3cr+t')}".encode())
        assert creds["fermax_auth_basic"] == f"Basic {token.decode()}"
