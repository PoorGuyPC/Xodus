"""Residual branding scanner: term matching, surfaces, allowlist and gate modes."""
import contextlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("residual_branding_scan", HERE / "residual-branding-scan.py")
scan = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = scan
SPEC.loader.exec_module(scan)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def clean_image(root: Path) -> None:
    """A staged root that carries only Xodus identity and legitimate attribution."""
    write(root / "usr/lib/os-release", 'NAME="Xodus"\nPRETTY_NAME="Xodus"\nID=xodus\nID_LIKE=arch\n'
          'HOME_URL="https://github.com/chewtoo22-rgb/Xodus"\nIMAGE_ID="xodus"\n')
    (root / "etc").mkdir(parents=True, exist_ok=True)
    os.symlink("../usr/lib/os-release", root / "etc/os-release")
    write(root / "etc/hostname", "# SPDX-License-Identifier: GPL-3.0-or-later\nxodus-live\n")
    write(root / "etc/motd", "Xodus // NiceC0re Foundation\nDevelopment preview — pearOS-derived Arch Linux build.\n")
    write(root / "etc/default/grub", 'GRUB_DISTRIBUTOR="Xodus"\nGRUB_THEME="/usr/share/grub/themes/Xodus/theme.txt"\n')
    write(root / "etc/sddm.conf.d/20-xodus-theme.conf", "[Theme]\nCurrent=Xodus\n")
    write(root / "usr/share/applications/pearos-systemsettings.desktop",
          "[Desktop Entry]\nType=Application\nName=Xodus Settings\nExec=systemsettings1\n"
          "Icon=pearos-settings\nX-KDE-PluginInfo-Author=pearOS team\n")
    write(root / "usr/share/applications/pearos-welcome.desktop",
          "[Desktop Entry]\nType=Application\nName=Welcome to pearOS\nHidden=true\n")
    write(root / "usr/share/plasma/plasmoids/org.pearos.dock/metadata.json", json.dumps(
        {"KPlugin": {"Id": "org.pearos.dock", "Name": "Xodus Dock",
                     "Authors": [{"Name": "pearOS Team", "Email": "dev@pearos.xyz"}],
                     "Website": "https://pearos.xyz"}}))
    write(root / "usr/share/plasma/plasmoids/org.pearos.dock/contents/ui/main.qml",
          'import QtQuick 2.15\nimport PearDock 1.0\n// pearOS dock entry\n'
          'Item { property string source: "qrc:/PearDock/icon.svg"; Text { text: i18n("Applications") } }\n')
    write(root / "usr/share/grub/themes/Xodus/theme.txt", 'title-text: ""\n+ label { text = "Xodus" }\n')
    write(root / "usr/share/grub/themes/Xodus/icons/manjaro.png", "png")
    write(root / "usr/share/pixmaps/manjaro-logo.png", "png")
    write(root / "usr/share/pixmaps/xodus-app-icon.png", "png")
    write(root / "usr/share/wallpapers/Xodus/COPYRIGHT.txt", "Wallpaper derived from pearOS artwork.\n")
    write(root / "usr/share/licenses/pearos-settings/LICENSE", "Copyright pearOS\n")
    write(root / "var/lib/pacman/local/pearos-settings-26.7.0-4/desc", "%NAME%\npearos-settings\n")
    write(root / "etc/xdg/kdeglobals", "[KDE]\nLookAndFeelPackage=com.pearos.desktop\n# pearOS defaults\n")


class TermTests(unittest.TestCase):
    def setUp(self):
        self.terms, _ = scan.load_rules(scan.DEFAULT_RULES)

    def ids(self, text):
        return sorted({term.id for term, _ in scan.match_terms(text, self.terms)})

    def test_labels_are_standalone_display_names(self):
        self.assertEqual(self.ids("Welcome to pearOS!"), ["pearos-name"])
        self.assertEqual(self.ids("About pear OS"), ["pearos-name"])
        self.assertEqual(self.ids("Sign in with Pear ID"), ["pear-word"])
        self.assertEqual(self.ids("Open PearDock settings"), ["pear-product"])
        self.assertEqual(self.ids("https://wiki.pearos.xyz"), ["pearos-domain"])
        self.assertEqual(self.ids("pearOS NiceC0re"), ["nicec0re-name", "pearos-name"])
        self.assertEqual(self.ids("Manjaro and CachyOS"), ["cachyos-name", "manjaro-name"])

    def test_identifiers_are_not_labels(self):
        for text in ("pearos-settings", "org.pearos.dock", "/usr/share/pearOS-installer", "pear-plymouth",
                     "LookAndFeelPackage=com.pearos.desktop", "pearOS-derived"):
            self.assertEqual(self.ids(text), ["pear-token"], text)
        self.assertEqual(self.ids("linux-cachyos"), ["cachyos-token"])

    def test_english_words_do_not_match(self):
        for text in ("Appearance", "disappear", "a spear", "pearl", "Pearl Jam", "appears"):
            self.assertEqual(self.ids(text), [], text)


class BareIdentifierTests(unittest.TestCase):
    """Lines taken from the first Core ISO Build scan (run 52823647703)."""

    def setUp(self):
        self.terms, _ = scan.load_rules(scan.DEFAULT_RULES)

    def kinds(self, mode, text):
        kinds = []
        for _, segment, prefix in scan.text_segments(mode, text):
            for term, match in scan.match_terms(segment, self.terms):
                kind = term.kind
                if kind == "label" and prefix is not None and scan.is_bare_identifier(prefix, segment, match):
                    kind = "identifier"
                kinds.append((term.id, kind))
        return kinds

    def test_config_ids_are_identifiers(self):
        for line in ("plugin=PearDock", "Theme=pearOS", "Image=pearOS",
                     '[{"id":105,"name":"PearAppTitle","title":"Xodus App Title"}]'):
            self.assertEqual({k for _, k in self.kinds("text", line)}, {"identifier"}, line)

    def test_display_values_stay_labels(self):
        for line in ('text="pearOS Bootloader"', "DefaultProfile=pearOS Normal.profile",
                     "activate widget 142=Meta+Space,none,Activate Pear Dock Widget",
                     'name: "Preparing your system for pearOS NiceC0re"', "productName: pearOS",
                     'title-text: "pearOS"', "pearOS NiceC0re \\r (\\l)",
                     "grub-install --bootloader-id=pearOS --removable", 'GRUB_DISTRIBUTOR="pearOS"'):
            self.assertIn("label", {k for _, k in self.kinds("text", line)}, line)

    def test_qml_literals(self):
        self.assertEqual(self.kinds("qml", 'if (plasmoid.pluginName === "PearDock") {}'),
                         [("pear-product", "identifier")])
        self.assertEqual(self.kinds("qml", 'Text { text: "PearDock" }'), [("pear-product", "label")])
        self.assertEqual(self.kinds("qml", 'title: i18n("PearClock")'), [("pear-product", "label")])
        self.assertEqual(self.kinds("qml", 'label: "Welcome to pearOS"'), [("pearos-name", "label")])
        self.assertEqual(self.kinds("qml", 'console.log("PearCalendar: events raw =", raw)'), [])

    def test_capitalised_ini_name_keys_and_lone_tokens_stay_labels(self):
        # Name= / GenericName= / _k_friendly_name= in KDE configs and Konsole
        # profiles are shown; a term alone on its line (HTML body, text file)
        # has no key that marks it as an ID.
        for line in ("Name=pearOS", "Name[de]=PearDock", "GenericName=NiceC0re",
                     "_k_friendly_name=PearDock", "pearOS", "  NiceC0re", "PearDock,"):
            self.assertEqual({k for _, k in self.kinds("text", line)}, {"label"}, line)
        # Lowercase name in JSON or QML still selects a runtime ID.
        self.assertEqual({k for _, k in self.kinds("text", '{"name":"PearClock"}')}, {"identifier"})
        self.assertEqual(self.kinds("qml", 'property string name: "PearClock"'), [("pear-product", "identifier")])

    def test_desktop_and_metadata_names_are_always_labels(self):
        self.assertEqual(self.kinds("desktop-entry", "[Desktop Entry]\nName=pearOS\n"), [("pearos-name", "label")])
        self.assertEqual(self.kinds("metadata", "[Icon Theme]\nName=pearOS\n"), [("pearos-name", "label")])


class GlobTests(unittest.TestCase):
    def test_double_star(self):
        rx = scan.glob_regex("usr/share/**/*.desktop")
        self.assertTrue(rx.match("usr/share/a.desktop"))
        self.assertTrue(rx.match("usr/share/x/y/a.desktop"))
        self.assertFalse(rx.match("usr/share/x/a.desktopx"))
        self.assertTrue(scan.glob_regex("etc/xdg/*rc").match("etc/xdg/kdeglobalsrc"))
        self.assertFalse(scan.glob_regex("etc/xdg/*rc").match("etc/xdg/sub/kwinrc"))

    def test_walk_pruning(self):
        self.assertTrue(scan.could_contain(("usr",), ("usr", "share", "*.desktop")))
        self.assertTrue(scan.could_contain(("usr", "share", "x"), ("usr", "share", "**")))
        self.assertFalse(scan.could_contain(("var",), ("usr", "share", "**")))
        self.assertFalse(scan.could_contain(("work",), ("*.iso",)))
        self.assertTrue(scan.could_contain(("home", "liveuser"), ("home", "*", ".config", "*rc")))
        self.assertTrue(scan.could_contain(("a", "b", "c"), ("**",)))

    def test_unsafe_globs_rejected(self):
        for bad in ("", "/etc/motd", "../etc", "usr/../../x"):
            with self.assertRaises(scan.ScanError):
                scan.glob_regex(bad)


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.image = self.base / "image"
        clean_image(self.image)

    def tearDown(self):
        self.tmp.cleanup()

    def run_scan(self, *extra, mode="enforce", roots=None):
        roots = roots or [f"image={self.image}"]
        argv = [arg for root in roots for arg in ("--root", root)]
        argv += ["--output-dir", str(self.base / "out"), "--mode", mode, *extra]
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = scan.main(argv)
        report = json.loads((self.base / "out/xodus-residual-branding-report.json").read_text())
        return code, report, out.getvalue()

    def failing(self, report):
        return sorted((h["path"], h["term"]) for h in report["failing"])

    def test_clean_image_passes(self):
        code, report, _ = self.run_scan()
        self.assertEqual(code, 0, report["failing"])
        self.assertEqual(report["status"], "pass")
        allowed = {(h["path"], h["term"]) for h in report["allowed"]}
        self.assertIn(("etc/motd", "nicec0re-name"), allowed)
        self.assertIn(("etc/motd", "pear-token"), allowed)
        self.assertIn(("usr/share/pixmaps/manjaro-logo.png", "manjaro-name"), allowed)
        self.assertIn(("usr/share/grub/themes/Xodus/icons/manjaro.png", "manjaro-name"), allowed)
        info = {(h["path"], h["term"]) for h in report["info"]}
        self.assertIn(("etc/xdg/kdeglobals", "pear-token"), info)
        self.assertTrue((self.base / "out/xodus-residual-branding-report.md").is_file())
        skipped = {s["path"]: s["reason"] for s in report["skipped"]}
        self.assertEqual(skipped.get("etc/os-release"), "symlink not followed")

    def test_residual_labels_fail_each_surface(self):
        write(self.image / "usr/lib/os-release", 'NAME="pearOS NiceC0re"\nHOME_URL="https://pearOS.xyz"\n')
        write(self.image / "usr/share/applications/about.desktop",
              "[Desktop Entry]\nName=About This Mac\nComment=pearOS System Settings\n"
              "[Desktop Action info]\nName=Pear ID\n")
        write(self.image / "usr/share/plasma/plasmoids/org.pearos.dock/metadata.json",
              json.dumps({"KPlugin": {"Name": "PearDock", "Authors": [{"Name": "pearOS Team"}]}}))
        write(self.image / "usr/share/sddm/themes/Xodus/Main.qml", 'Text { text: "Welcome to pearOS" }\n')
        write(self.image / "usr/share/calamares/branding/xodus/branding.desc",
              "strings:\n    productName: pearOS\n    # productUrl: comment only pearOS\n")
        write(self.image / "etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=pear-plymouth\n")
        write(self.image / "usr/share/plymouth/themes/pear-plymouth/pear.script", "x\n")
        write(self.image / "usr/share/wallpapers/pearOS-Light/contents/1.png", "png")
        code, report, out = self.run_scan()
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        got = self.failing(report)
        for expected in [
            ("usr/lib/os-release", "pearos-name"), ("usr/lib/os-release", "nicec0re-name"),
            ("usr/lib/os-release", "pearos-domain"),
            ("usr/share/applications/about.desktop", "pearos-name"),
            ("usr/share/applications/about.desktop", "pear-word"),
            ("usr/share/plasma/plasmoids/org.pearos.dock/metadata.json", "pear-product"),
            ("usr/share/sddm/themes/Xodus/Main.qml", "pearos-name"),
            ("usr/share/calamares/branding/xodus/branding.desc", "pearos-name"),
            ("etc/plymouth/plymouthd.conf", "pear-token"),
            ("usr/share/plymouth/themes/pear-plymouth", "pear-token"),
            ("usr/share/wallpapers/pearOS-Light", "pearos-name"),
        ]:
            self.assertIn(expected, got)
        # A flagged directory is reported once, not once per child.
        self.assertFalse(any(p.startswith("usr/share/plymouth/themes/pear-plymouth/") for p, _ in got))
        self.assertFalse(any(p.startswith("usr/share/wallpapers/pearOS-Light/") for p, _ in got))
        # Comment lines are not user-visible.
        lines = [h["line"] for h in report["failing"] if h["path"].endswith("branding.desc")]
        self.assertEqual(lines, [2])
        self.assertIn("HIT image:/usr/lib/os-release:1", out)

    def test_report_mode_records_but_passes(self):
        write(self.image / "etc/hostname", "pearOS-Live-System\n")
        code, report, _ = self.run_scan(mode="report")
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "hits")
        self.assertEqual(self.failing(report), [("etc/hostname", "pear-token")])

    def test_allowlist_is_narrow(self):
        # The motd entry admits the attribution line but not a pearOS welcome.
        write(self.image / "etc/motd", "Welcome to pearOS NiceC0re!\n")
        code, report, _ = self.run_scan()
        self.assertEqual(code, 1)
        self.assertEqual(self.failing(report), [("etc/motd", "pearos-name")])

    def test_custom_allowlist_contains_and_unused(self):
        write(self.image / "usr/share/applications/a.desktop", "[Desktop Entry]\nName=Pear ID\nComment=pearOS\n")
        allow = write(self.base / "allow.json", json.dumps({"schema": 1, "entries": [
            {"path": "usr/share/applications/a.desktop", "contains": "Pear ID", "reason": "test: compatibility label"},
            {"path": "nothing/**", "reason": "test: stale entry is reported"}]}))
        code, report, _ = self.run_scan("--allowlist", str(allow))
        self.assertEqual(code, 1)
        self.assertIn(("usr/share/applications/a.desktop", "pearos-name"), self.failing(report))
        self.assertNotIn(("usr/share/applications/a.desktop", "pear-word"), self.failing(report))
        self.assertEqual([u["path"] for u in report["unused_allowlist_entries"]], ["nothing/**"])

    def test_symlinks_are_never_followed(self):
        outside = write(self.base / "host-secret/motd", "Welcome to pearOS\n")
        (self.image / "usr/share/applications/evil.desktop").symlink_to(outside)
        os.symlink(self.base / "host-secret", self.image / "usr/share/wallpapers/link")
        code, report, _ = self.run_scan()
        self.assertEqual(code, 0, report["failing"])
        reasons = {s["path"]: s["reason"] for s in report["skipped"]}
        self.assertEqual(reasons["usr/share/applications/evil.desktop"], "symlink not followed")

    def test_binary_files_are_skipped(self):
        (self.image / "usr/share/applications/blob.desktop").write_bytes(b"Name=pearOS\0\0")
        code, report, _ = self.run_scan()
        self.assertEqual(code, 0)
        self.assertIn("usr/share/applications/blob.desktop", {s["path"] for s in report["skipped"]})

    def test_undecodable_file_names_are_reported_not_fatal(self):
        # os.walk returns lone surrogates for names that are not UTF-8; the
        # JSON report and the log must still be written, in report mode too.
        raw = os.fsencode(str(self.image)) + b"/usr/share/wallpapers/pearOS-\xff"
        os.makedirs(raw)
        (Path(os.fsdecode(os.fsencode(str(self.image)) + b"/usr/share/applications/x\xfe.desktop"))
         .write_bytes(b"[Desktop Entry]\nName=pearOS \xff\n"))
        code, report, out = self.run_scan(mode="report")
        self.assertEqual(code, 0)
        got = self.failing(report)
        self.assertIn(("usr/share/wallpapers/pearOS-\\xff", "pearos-name"), got)
        self.assertIn(("usr/share/applications/x\\xfe.desktop", "pearos-name"), got)
        self.assertIn("pearOS-\\xff", out)

    def test_metadata_with_byte_order_mark_is_parsed(self):
        (self.image / "usr/share/plasma/look-and-feel/x").mkdir(parents=True)
        (self.image / "usr/share/plasma/look-and-feel/x/metadata.json").write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"KPlugin": {"Name": "pearOS Look"}}).encode())
        code, report, _ = self.run_scan()
        self.assertEqual(code, 1)
        self.assertIn(("usr/share/plasma/look-and-feel/x/metadata.json", "pearos-name"), self.failing(report))

    def test_installer_scripts_and_konsole_profiles_are_scanned(self):
        inst = self.image / "usr/share/pearOS-installer"
        write(inst / "system_install/frontend/main.js",
              '// pearOS installer main\nconsole.log("pearOS boot");\nwin.setTitle("pearOS Installer");\n')
        write(inst / "post-install/post_setup", 'cat > "$F" <<EOF\nName=pearOS First Theme Setup\nEOF\n')
        write(self.image / "etc/skel/.local/share/konsole/pearOS Normal.profile", "[General]\nName=pearOS Normal\n")
        code, report, _ = self.run_scan()
        self.assertEqual(code, 1)
        got = self.failing(report)
        self.assertIn(("usr/share/pearOS-installer/system_install/frontend/main.js", "pearos-name"), got)
        self.assertIn(("usr/share/pearOS-installer/post-install/post_setup", "pearos-name"), got)
        self.assertIn(("etc/skel/.local/share/konsole/pearOS Normal.profile", "pearos-name"), got)
        lines = [h["line"] for h in report["failing"] if h["path"].endswith("main.js")]
        self.assertEqual(lines, [3])  # comment and console.log lines are not shown to users

    def test_scan_crash_exits_2_not_1(self):
        def boom(*_args, **_kwargs):
            raise RuntimeError("simulated scanner bug")
        original = scan.Scanner.scan
        scan.Scanner.scan = boom
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                code = scan.main(["--root", f"image={self.image}", "--output-dir", str(self.base / "o"),
                                  "--mode", "report"])
        finally:
            scan.Scanner.scan = original
        self.assertEqual(code, 2)
        self.assertIn("scan aborted (RuntimeError", err.getvalue())

    def test_iso_profile_and_artifact_roots(self):
        iso, profile, artifacts = self.base / "iso", self.base / "profile", self.base / "artifacts"
        write(iso / "syslinux/archiso_head.cfg", "# pearOS comment\nMENU TITLE Xodus\n")
        write(iso / "loader/entries/01.conf", "title   pearOS NiceC0re arch (x86_64, UEFI)\n")
        write(iso / "pearOS/boot/x86_64/vmlinuz-linux", "k")
        write(profile / "efiboot/ploader/ploader.conf", 'menuentry "Xodus arch" {\n')
        write(profile / "efiboot/ploader/theme/icons/os_pearos.png", "png")
        write(profile / "efiboot/ploader/theme/icons/os_manjaro.png", "png")
        write(profile / "efiboot/ploader/theme/pearOS-splash.png", "png")
        write(artifacts / "Xodus-reference-2026.12.30-x86_64.iso", "iso")
        write(artifacts / "pearOS-NiceC0re-x86_64.iso", "iso")
        code, report, _ = self.run_scan(roots=[f"image={self.image}", f"iso={iso}", f"profile={profile}",
                                               f"artifacts={artifacts}"])
        self.assertEqual(code, 1)
        self.assertEqual(report["missing_roots"], [])
        got = self.failing(report)
        self.assertIn(("loader/entries/01.conf", "pearos-name"), got)
        self.assertIn(("pearOS", "pearos-name"), got)
        self.assertIn(("efiboot/ploader/theme/pearOS-splash.png", "pearos-name"), got)
        # The unused per-OS icon is allow-listed by its exact path only.
        self.assertNotIn(("efiboot/ploader/theme/icons/os_pearos.png", "pearos-name"), got)
        self.assertIn(("pearOS-NiceC0re-x86_64.iso", "pearos-name"), got)
        self.assertNotIn(("syslinux/archiso_head.cfg", "pearos-name"), got)
        self.assertNotIn(("efiboot/ploader/theme/icons/os_manjaro.png", "manjaro-name"), got)
        self.assertFalse(any(p.startswith("Xodus-reference") for p, _ in got))

    def test_required_root_missing_exits_2(self):
        code, report, _ = self.run_scan("--require-root", "iso")
        self.assertEqual(code, 2)
        self.assertIn("iso", report["missing_roots"])

    def test_bad_rules_and_allowlist_exit_2(self):
        bad = write(self.base / "bad.json", json.dumps({"schema": 1, "entries": [{"path": "etc/motd", "reason": "x"}]}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scan.main(["--root", f"image={self.image}", "--output-dir", str(self.base / "o"),
                                        "--allowlist", str(bad)]), 2)
        unknown = write(self.base / "unknown.json", json.dumps({"schema": 1, "entries": [
            {"path": "etc/motd", "terms": ["no-such-term"], "reason": "unknown term is rejected"}]}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scan.main(["--root", f"image={self.image}", "--output-dir", str(self.base / "o"),
                                        "--allowlist", str(unknown)]), 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scan.main(["--root", "image", "--output-dir", str(self.base / "o")]), 2)

    def test_annotations(self):
        write(self.image / "etc/hostname", "pearOS-Live-System\n")
        _, _, out = self.run_scan("--github-annotations", mode="report")
        self.assertIn("::warning title=Residual branding (pear-token)::image:/etc/hostname:1", out)
        self.assertIn("::notice title=Residual branding summary::1 hit(s) in 1 path(s): image:/etc/hostname", out)


class ShippedFilesTests(unittest.TestCase):
    def test_rules_and_allowlist_load(self):
        terms, surfaces = scan.load_rules(scan.DEFAULT_RULES)
        entries = scan.load_allowlist(scan.DEFAULT_ALLOWLIST, terms, surfaces)
        self.assertTrue(all(len(e.reason) >= 10 for e in entries))
        self.assertEqual({s.root for s in surfaces}, {"image", "iso", "profile", "artifacts"})

    def test_first_scan_id_hits_are_allowed_narrowly(self):
        # The seven hits from the first CI scan (PR #210) that are runtime IDs or unused icons.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            image, iso, profile = base / "image", base / "iso", base / "profile"
            clean_image(image)
            setup = image / "usr/share/pearOS-installer/system_install/setup"
            write(setup, "\n".join([
                'pacman-key --populate archlinux manjaro &> /dev/null || echo "Warning: keyring populate failed"',
                'pacman-key --add "/extras/keys/pearos.gpg" || echo "Warning: failed to import pearos keyring"',
                'pacman-key --lsign-key 4C1A9F3C131ACA95 || echo "Warning: failed to lsign pearos key"',
                'echo "Welcome to pearOS"',
                'grub-install --bootloader-id=pearOS --removable']) + "\n")
            write(image / "usr/share/pearOS-installer/post-install/post_setup",
                  '    SDDM_THEMES="Xodus pearOS pearOS-dark"\necho "Configuring passwordless sudo for pearOS apps..."\n')
            write(image / "etc/skel/.config/konsolerc", "[Desktop Entry]\nDefaultProfile=pearOS Normal.profile\n")
            write(iso / "EFI/BOOT/theme/icons/os_pearos.png", "png")
            write(profile / "efiboot/ploader/theme/icons/os_pearos.png", "png")
            write(profile / "efiboot/ploader/theme/icons/os_pearos-v2.png", "png")
            argv = ["--root", f"image={image}", "--root", f"iso={iso}", "--root", f"profile={profile}",
                    "--output-dir", str(base / "out")]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = scan.main(argv)
            report = json.loads((base / "out/xodus-residual-branding-report.json").read_text())
        mine = ("usr/share/pearOS-installer/", "etc/skel/.config/konsolerc", "EFI/", "efiboot/")
        allowed = sorted({(h["path"], h["line"]) for h in report["allowed"] if h["path"].startswith(mine)})
        self.assertEqual(allowed, [
            ("EFI/BOOT/theme/icons/os_pearos.png", None),
            ("efiboot/ploader/theme/icons/os_pearos.png", None),
            ("etc/skel/.config/konsolerc", 2),
            ("usr/share/pearOS-installer/post-install/post_setup", 1),
            ("usr/share/pearOS-installer/system_install/setup", 1),
            ("usr/share/pearOS-installer/system_install/setup", 2),
            ("usr/share/pearOS-installer/system_install/setup", 3),
        ])
        # Shown text on the same files, and a renamed icon, still fail.
        self.assertEqual(code, 1)
        self.assertEqual(sorted({(h["path"], h["line"]) for h in report["failing"]}), [
            ("efiboot/ploader/theme/icons/os_pearos-v2.png", None),
            ("usr/share/pearOS-installer/post-install/post_setup", 2),
            ("usr/share/pearOS-installer/system_install/setup", 4),
            ("usr/share/pearOS-installer/system_install/setup", 5),
        ])


if __name__ == "__main__":
    unittest.main()
