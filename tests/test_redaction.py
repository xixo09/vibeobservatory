import sqlite3
import unittest

from vibeobservatory import secrets_audit
from vibeobservatory.classify import redact_secrets, redact_text
from vibeobservatory.store import Store

R = "<redacted>"


class SecretRedactionTest(unittest.TestCase):
    def check(self, raw: str, *secrets: str, keep: tuple[str, ...] = ()):
        out = redact_secrets(raw)
        for s in secrets:
            self.assertNotIn(s, out, f"{raw!r} -> {out!r}")
        for k in keep:
            self.assertIn(k, out, f"{raw!r} -> {out!r}")
        return out

    def test_password_manager_variables(self):
        self.check('export BW_SESSION="sessXYZ123=="', "sessXYZ123", keep=("BW_SESSION=",))
        self.check('$env:BW_SESSION = "sessXYZ123=="', "sessXYZ123", keep=("$env:BW_SESSION",))
        self.check("$env:BWS_ACCESS_TOKEN='0.abcd-efgh.secretpart'", "secretpart")
        self.check("set BW_PASSWORD=hunter2&& bw unlock --passwordenv BW_PASSWORD", "hunter2",
                   keep=("--passwordenv BW_PASSWORD",))
        self.check("[Environment]::SetEnvironmentVariable('BW_SESSION', 'sessXYZ', 'User')", "sessXYZ")

    def test_secret_flags(self):
        self.check("bw list items --session sessXYZ123", "sessXYZ123", keep=("--session " + R,))
        self.check("tool --token=abc123 --password 'p w' --verbose", "abc123", "p w", keep=("--verbose",))
        self.check("gh api --access-token tok987", "tok987")
        self.check("grep -rn \"--session\" docs/", keep=('"--session" docs/',))

    def test_dash_p_only_for_password_tools(self):
        self.check("mysql -u root -pS3cret db", "S3cret", keep=("db",))
        self.assertEqual(redact_secrets("mysql -u root -p db"), "mysql -u root -p db")
        self.check("sshpass -p S3cret ssh host", "S3cret", keep=("ssh host",))
        self.check("7z x a.7z -pS3cret", "S3cret")
        self.check("zip -P S3cret a.zip f", "S3cret", keep=("a.zip",))
        self.assertEqual(redact_secrets("python -m pytest -p no:cacheprovider"), "python -m pytest -p no:cacheprovider")
        self.assertEqual(redact_secrets("ssh -p 2222 host"), "ssh -p 2222 host")

    def test_urls_and_headers(self):
        self.check("git clone https://user:ghtok123@github.com/x/y.git", "ghtok123", keep=("@github.com",))
        self.check("curl 'https://b.s3.amazonaws.com/k?X-Amz-Signature=abcdef&X-Amz-Credential=AKX&foo=1'",
                   "abcdef", "AKX", keep=("foo=1",))
        self.check("curl https://h/x?api_key=k123&sig=s456", "k123", "s456")
        self.check("curl -u admin:S3cret https://h/api", "S3cret", keep=("admin:",))
        self.check('curl -H "Authorization: Basic YWRtaW46cGFzcw==" https://h', "YWRtaW46cGFzcw")
        self.check("Invoke-RestMethod -Headers @{Authorization='Bearer eyJhbGciOi.x.y'}", "eyJhbGciOi")

    def test_bw_positional(self):
        self.assertEqual(redact_secrets("bw unlock hunter2 --raw"), f"bw unlock {R} --raw")
        self.assertEqual(redact_secrets('bw unlock "my pass phrase" --raw'), f"bw unlock {R} --raw")
        self.assertEqual(redact_secrets("bw login user@example.com hunter2 --method 0 --code 123456"),
                         f"bw login {R} {R} --method 0 --code {R}")
        self.assertEqual(redact_secrets("bw login --apikey"), "bw login --apikey")
        self.assertEqual(redact_secrets("bw unlock --passwordfile C:\\x\\pw.txt"), "bw unlock --passwordfile C:\\x\\pw.txt")
        self.assertEqual(redact_secrets("bw get item github"), "bw get item github")
        self.assertEqual(redact_secrets("bw.exe unlock hunter2; echo ok"), f"bw.exe unlock {R}; echo ok")
        self.assertEqual(redact_secrets(r"& 'C:\Tools\bw.exe' unlock hunter2"), rf"& 'C:\Tools\bw.exe' unlock {R}")
        self.assertEqual(redact_secrets("/usr/local/bin/bw login a@b.c pw"), f"/usr/local/bin/bw login {R} {R}")
        self.assertEqual(redact_secrets("obw unlock x"), "obw unlock x")

    def test_redact_text_is_always_on(self):
        self.assertNotIn("sessXYZ", redact_text("bw sync --session sessXYZ"))
        self.assertEqual(redact_text(None), "")


# Fake values, assembled from parts so secret scanners do not flag this file.
FAKE = "Zx9Qw7Er" + "5Ty3Ui1Op" + "0As8Df6Gh4Jk2L"
JWT = ".".join(["ey" + "JhbGciOiJIUzI1NiJ9", "ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0", "dozjgNryP4J3" + "jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"])
PEM_KIND = "OPENSSH " + "PRIVATE" + " KEY"
PEM = f"-----BEGIN {PEM_KIND}-----\nb3BlbnNzaC1rZXktdjEAAAAA{FAKE}\n{FAKE}==\n-----END {PEM_KIND}-----"
SLACK = "https://hooks." + "slack.com/services/" + "T0000/B0000/" + FAKE


class MoreSecretShapesTest(unittest.TestCase):
    check = SecretRedactionTest.check
    def test_logins_with_dash_p(self):
        self.check(f"aws --profile dev configure set aws_secret_access_key {FAKE}", FAKE)
        self.check(f"docker login -u me -p {FAKE} registry.example.com", FAKE, keep=("registry.example.com",))
        self.check(f"podman login -p={FAKE} quay.io", FAKE)
        self.check(f"az login --service-principal -u app -p {FAKE} --tenant t", FAKE, keep=("--tenant t",))
        self.check(f"aws configure set aws_secret_access_key {FAKE}", FAKE, keep=("aws_secret_access_key",))
        self.check(f"aws configure set profile.dev.aws_session_token '{FAKE}'", FAKE)

    def test_secret_variable_names(self):
        for name in ('MYKEY', 'MYTOKEN', 'MYSECRET', 'MYPASS', 'MYPWD', 'MYCREDENTIAL'):
            self.check(f"{name}={FAKE}", FAKE)
        for raw in (f"Server=db;Pwd={FAKE}", f"Pwd={FAKE};Server=db"):
            self.check(raw, FAKE)
        for raw in (f"AWS_SECRET_ACCESS_KEY={FAKE} aws s3 ls", f"export DB_PASSWORD='{FAKE}'", f"set MYSQL_PWD={FAKE}",
                    f"$env:SERVICE_CREDENTIAL = \"{FAKE}\"", f"API_KEY={FAKE}", f"apiKey={FAKE}",
                    f"npmAuthToken={FAKE}", f"SECRET_KEY_BASE={FAKE}", f"export GH_PASS={FAKE}",
                    f'{{"clientSecret": "{FAKE}", "name": "demo"}}'):
            self.check(raw, FAKE)
        self.check(f'{{"clientSecret": "{FAKE}", "name": "demo"}}', FAKE, keep=('"name": "demo"',))

    def test_tokens_webhooks_and_keys(self):
        self.check(f"curl -d ok {SLACK}", FAKE, keep=("hooks.slack.com/services/",))
        self.check(f"token {JWT}", JWT.split(".")[1], JWT.split(".")[2])
        self.check(f"npm config set //registry.npmjs.org/:_authToken npm_{FAKE}", FAKE, keep=(":_authToken",))
        self.check(f"//registry.npmjs.org/:_authToken={FAKE}", FAKE)
        out = self.check(f"cat key\n{PEM}\necho done", FAKE, keep=("echo done", f"-----BEGIN {PEM_KIND}-----"))
        self.assertNotIn("b3BlbnNzaC1rZXkt", out)
        self.check(f"-----BEGIN {PEM_KIND}----- b3BlbnNzaC1rZXktdjEAAAAA{FAKE}", FAKE)  # truncated, no END line
        self.check(f"git clone https://x:ghs_{FAKE}@github.com/o/r.git", FAKE)
        self.check(f"echo gho_{FAKE}", FAKE)

    def test_normal_text_is_kept(self):
        for text in ("MONKEY=banana make test", "python run.py --max-tokens 100", "print(token_count)",
                     "token_count=12 max_tokens=4096", "PWD=/home/dev/app", "OLDPWD=", "KEY_FILE=/etc/ssl/site.pem",
                     "AWS_PROFILE=dev aws s3 ls", "docker run -p 8080:80 nginx", "docker login registry.example.com",
                     "az group list -o table", "aws configure set region eu-west-1", "if (a == b) { x = 1 }",
                     "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ\n-----END CERTIFICATE-----",
                     '{"tokens": 120, "name": "demo"}', "see hooks.slack.com/apps for help"):
            self.assertEqual(redact_secrets(text), text)

    def test_no_catastrophic_backtracking(self):
        import time
        hostile = ["a=" * 20000, "docker login " + "x " * 20000, "aws configure set " + "a " * 20000,
                   "-----BEGIN PRIVATE" + " KEY-----" + "-" * 40000, "eyJ" + "a" * 40000 + ".", '"k":' * 20000,
                   "$env:" * 20000, "-----BEGIN " + "A " * 20000, "Bearer " * 20000, ":_auth " * 20000]
        for text in hostile:
            t = time.perf_counter()
            redact_secrets(text)
            self.assertLess(time.perf_counter() - t, 2.0, text[:30])


class SecretsTagTest(unittest.TestCase):
    def test_shell(self):
        for cmd in ("bw list items --search github", "wsl -e bw unlock --raw", "op read op://vault/item/password",
                    "$env:BW_SESSION = <redacted>", "Get-Secret -Name api", "Write-Host x; rbw get foo",
                    "powershell -NoProfile -Command \"bws secret list\""):
            self.assertEqual(secrets_audit.tags_for("shell", "shell", cmd, {}), ["secrets"], cmd)
        for cmd in ("git status", "echo bw", "Get-ChildItem C:\\bw", "python -m pip list", "obw list"):
            self.assertEqual(secrets_audit.tags_for("shell", "shell", cmd, {}), [], cmd)

    def test_mcp_and_files(self):
        self.assertEqual(secrets_audit.tags_for("mcp", "mcp", "bitwarden.get_item", {"server": "bitwarden"}), ["secrets"])
        self.assertEqual(secrets_audit.tags_for("mcp", "mcp", "github.search", {"server": "github"}), [])
        self.assertEqual(secrets_audit.tags_for("file_read", "file", "D:\\vault\\db.kdbx", {}), ["secrets"])
        self.assertEqual(secrets_audit.tags_for("file_read", "file", "/home/u/.config/Bitwarden CLI/data.json", {}), ["secrets"])
        self.assertEqual(secrets_audit.tags_for("file_read", "file", "C:\\src\\app.py", {}), [])
        self.assertEqual(secrets_audit.tags_for("web_search", "internet", "bitwarden cli docs", {}), [])

    def test_store_merges_tag_into_also(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, session_key, ts, kind, category, tool, target,"
                    " evidence, source, source_ref UNIQUE, tool_use_id, est_tokens, detail)")
        store = Store(con)
        store.add_event("s", "2026-01-01T00:00:00Z", "shell", "shell", "test", "s:1",
                        target="bw list items", detail={"description": "list", "also": ["internet"]})
        store.add_event("s", "2026-01-01T00:00:01Z", "shell", "shell", "test", "s:2", target="git status")
        rows = con.execute("SELECT detail FROM events ORDER BY id").fetchall()
        self.assertIn('"also": ["internet", "secrets"]', rows[0][0])
        self.assertIsNone(rows[1][0])


class SecretNameTests(unittest.TestCase):
    def test_ordinary_words_are_not_secret_names(self):
        for name in ("BYPASS", "keyword", "KEYBOARD", "hotkey", "MONKEY", "max_tokens", "compass", "SSH_KEY_PATH"):
            self.assertEqual(redact_secrets(f"{name}=value1"), f"{name}=value1")
        for name in ("DBPASS", "DBPASSWORD", "authToken", "MYSECRETKEY", "GOOGLE_CREDENTIALS", "SERVICE_KEY"):
            self.assertNotIn("value1", redact_secrets(f"{name}=value1"), name)


if __name__ == "__main__":
    unittest.main()
