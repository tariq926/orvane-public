"""Installed apps: found where the desktop keeps them, known by name, refreshed when they change."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from orvane.action.desktop_apps import (
    AppCatalog,
    application_dirs,
    scan_desktop_apps,
    short_name,
)
from orvane.reflex.apps import MAX_APPS, AppEntry, AppResolver
from orvane.reflex.catalog import AppId


def _entry(directory: Path, stem: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}.desktop"
    path.write_text(f"[Desktop Entry]\n{body}\n", encoding="utf-8")
    return path


def _app(directory: Path, stem: str, name: str, *extra: str) -> Path:
    return _entry(directory, stem, "\n".join(("Type=Application", f"Name={name}", *extra)))


# Where apps are kept


def test_the_desktops_own_folders_come_first_then_flatpak_and_snap(tmp_path: Path) -> None:
    environ = {
        "XDG_DATA_HOME": str(tmp_path / "home-data"),
        "XDG_DATA_DIRS": f"{tmp_path / 'one'}:{tmp_path / 'two'}:{tmp_path / 'one'}",
    }

    dirs = application_dirs(environ, home=tmp_path / "home")

    assert dirs[:3] == (
        tmp_path / "home-data/applications",
        tmp_path / "one/applications",
        tmp_path / "two/applications",
    )
    assert tmp_path / "home/.local/share/flatpak/exports/share/applications" in dirs
    assert Path("/var/lib/flatpak/exports/share/applications") in dirs
    assert Path("/var/lib/snapd/desktop/applications") in dirs
    assert len(dirs) == len(set(dirs))


def test_without_xdg_settings_the_standard_folders_are_used(tmp_path: Path) -> None:
    dirs = application_dirs({}, home=tmp_path)

    assert dirs[:3] == (
        tmp_path / ".local/share/applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    )


# What is listed


def test_every_app_is_listed_however_many_there_are(tmp_path: Path) -> None:
    for index in range(700):
        _app(tmp_path, f"tool{index:03d}", f"Tool {index}")

    apps = scan_desktop_apps((tmp_path,))

    assert len(apps) == 700


def test_an_app_in_an_earlier_folder_hides_the_same_app_in_a_later_one(tmp_path: Path) -> None:
    _app(tmp_path / "user", "vlc", "My VLC")
    _app(tmp_path / "system", "vlc", "VLC media player")

    (app,) = scan_desktop_apps((tmp_path / "user", tmp_path / "system"))

    assert app.names[0] == "My VLC"
    assert app.path == tmp_path / "user/vlc.desktop"


@pytest.mark.parametrize(
    "body",
    [
        "Type=Application\nName=Hidden\nNoDisplay=true",
        "Type=Application\nName=Deleted\nHidden=true",
        "Type=Link\nName=A link\nURL=https://example.com",
        "Type=Application",  # no name
        "Type=Application\nName=Gone\nTryExec=/no/such/program/anywhere",
    ],
    ids=["no-display", "hidden", "not-an-application", "no-name", "missing-program"],
)
def test_entries_that_are_not_openable_apps_are_left_out(tmp_path: Path, body: str) -> None:
    _entry(tmp_path, "skipped", body)

    assert scan_desktop_apps((tmp_path,)) == ()


def test_a_broken_entry_does_not_hide_the_others(tmp_path: Path) -> None:
    (tmp_path / "broken.desktop").write_bytes(b"\xff\xfe not an entry")
    _app(tmp_path, "vlc", "VLC media player")

    assert [app.app_id for app in scan_desktop_apps((tmp_path,))] == [AppId("vlc")]


def test_an_app_is_known_by_its_name_its_kind_and_its_short_name(tmp_path: Path) -> None:
    _app(tmp_path, "org.kde.dolphin", "Dolphin", "GenericName=File Manager")
    _app(tmp_path, "vlc", "VLC media player", "GenericName=Media player")

    dolphin, vlc = scan_desktop_apps((tmp_path,))

    # Dolphin's short name is its own name, so it is not repeated.
    assert dolphin.names == ("Dolphin", "File Manager")
    assert vlc.names == ("VLC media player", "Media player", "vlc")


@pytest.mark.parametrize(
    ("app_id", "short"),
    [
        ("org.kde.dolphin", "dolphin"),
        ("parrot-burpsuite", "burpsuite"),
        ("kali-nmap", "nmap"),
        ("libreoffice-writer", "libreoffice writer"),
        ("vlc", "vlc"),
        ("com.github.some_app", "some app"),
        # A release channel is not part of what people call the app.
        ("firefox-esr", "firefox"),
        ("google-chrome-stable", "google chrome"),
        ("thunderbird-beta", "thunderbird"),
    ],
)
def test_the_short_name_is_what_people_call_the_app(app_id: str, short: str) -> None:
    assert short_name(app_id) == short


def test_terminal_tools_are_marked(tmp_path: Path) -> None:
    _app(tmp_path, "parrot-nmap", "nmap", "Terminal=true")

    (app,) = scan_desktop_apps((tmp_path,))

    assert app.terminal


# The catalog: every app for the open tool, the most useful for the quick path


def test_the_quick_path_keeps_graphical_apps_when_there_are_too_many(tmp_path: Path) -> None:
    for index in range(MAX_APPS):
        _app(tmp_path, f"atool{index:03d}", f"Tool {index}", "Terminal=true")
    _app(tmp_path, "zvlc", "Zed Player")

    catalog = AppCatalog((tmp_path,))

    quick = catalog.quick()
    assert len(quick.installed) == MAX_APPS
    assert AppId("zvlc") in quick.installed
    assert len(catalog.every().installed) == MAX_APPS + 1


def test_a_new_app_is_found_after_a_refresh_and_nothing_is_rescanned_otherwise(
    tmp_path: Path,
) -> None:
    _app(tmp_path, "vlc", "VLC media player")
    catalog = AppCatalog((tmp_path,))
    before = catalog.every()

    assert catalog.refresh() is False
    assert catalog.every() is before

    _app(tmp_path, "gimp", "GNU Image Manipulation Program")
    os.utime(tmp_path, (1, 1))  # a folder's time changes when an entry is added

    assert catalog.refresh() is True
    assert AppId("gimp") in catalog.every().installed


def test_a_folder_that_appears_later_is_scanned(tmp_path: Path) -> None:
    later = tmp_path / "flatpak"
    catalog = AppCatalog((tmp_path / "system", later))
    assert catalog.every().installed == frozenset()

    _app(later, "org.videolan.VLC", "VLC")

    assert catalog.refresh() is True
    assert AppId("org.videolan.VLC") in catalog.every().installed


# Names to ids, for the open tool


def test_a_name_finds_its_app_id(tmp_path: Path) -> None:
    _app(tmp_path, "vlc", "VLC media player", "GenericName=Media player")
    _app(tmp_path, "org.kde.dolphin", "Dolphin", "GenericName=File Manager")
    catalog = AppCatalog((tmp_path,))

    assert catalog.app_id_for("VLC") == "vlc"
    assert catalog.app_id_for("vlc media playr") == "vlc"  # a misheard word
    assert catalog.app_id_for("the file manager") == "org.kde.dolphin"
    assert catalog.app_id_for("org.kde.dolphin") == "org.kde.dolphin"
    assert catalog.app_id_for("something not installed") is None


def test_a_name_two_apps_share_finds_neither(tmp_path: Path) -> None:
    _app(tmp_path, "editor-one", "Text Editor")
    _app(tmp_path, "editor-two", "Text Editor")

    assert AppCatalog((tmp_path,)).app_id_for("text editor") is None


def test_a_fixed_resolver_is_its_own_source() -> None:
    resolver = AppResolver((AppEntry(AppId("vlc"), ("VLC",)),))

    assert resolver.current() is resolver


def test_a_name_finds_an_app_installed_since_the_last_scan(tmp_path: Path) -> None:
    catalog = AppCatalog((tmp_path,))
    _app(tmp_path, "gimp", "GNU Image Manipulation Program", "GenericName=Image Editor")
    os.utime(tmp_path, (2, 2))

    assert catalog.app_id_for("image editor") == "gimp"


def test_an_app_is_shown_by_its_own_name(tmp_path: Path) -> None:
    _app(tmp_path, "vlc", "VLC media player", "GenericName=Media player")
    catalog = AppCatalog((tmp_path,))

    assert catalog.name_of("vlc") == "VLC media player"
    assert catalog.name_of("not-installed") == "not-installed"


def test_firefox_esr_is_found_as_firefox(tmp_path: Path) -> None:
    _app(tmp_path, "firefox-esr", "Firefox ESR", "GenericName=Web Browser")
    catalog = AppCatalog((tmp_path,))

    assert catalog.app_id_for("firefox") == "firefox-esr"
