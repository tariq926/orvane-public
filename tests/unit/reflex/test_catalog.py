import pytest

from orvane.reflex.catalog import (
    CONTROL_KINDS,
    SIGNATURES,
    SLOT_WIDTHS,
    AppId,
    CloseApp,
    IntentKind,
    OpenApp,
    Percent,
    SetVolume,
    SlotType,
    Stop,
    VolumeUp,
    build_intent,
)


def test_every_intent_has_a_signature_and_every_slot_type_a_width() -> None:
    assert set(SIGNATURES) == set(IntentKind)
    assert set(SLOT_WIDTHS) == set(SlotType)
    assert all(1 <= low <= high for low, high in SLOT_WIDTHS.values())


def test_stop_cancel_and_panic_are_the_control_intents_and_take_no_slots() -> None:
    assert {IntentKind.STOP, IntentKind.CANCEL, IntentKind.PANIC} == CONTROL_KINDS
    assert all(not SIGNATURES[kind] for kind in CONTROL_KINDS)


def test_build_intent_fills_slots() -> None:
    assert build_intent(IntentKind.SET_VOLUME, {"level": Percent(40)}) == SetVolume(Percent(40))
    assert build_intent(IntentKind.OPEN_APP, {"app": AppId("firefox")}) == OpenApp(AppId("firefox"))
    assert build_intent(IntentKind.CLOSE_APP, {"app": AppId("vlc")}) == CloseApp(AppId("vlc"))
    assert build_intent(IntentKind.STOP, {}) == Stop()
    assert build_intent(IntentKind.VOLUME_UP, {}).kind is IntentKind.VOLUME_UP
    assert build_intent(IntentKind.VOLUME_UP, {}) == VolumeUp()


@pytest.mark.parametrize(
    ("kind", "values"),
    [
        (IntentKind.SET_VOLUME, {}),
        (IntentKind.STOP, {"level": Percent(1)}),
        (IntentKind.OPEN_APP, {"app": AppId("a"), "level": Percent(1)}),
    ],
)
def test_build_intent_refuses_the_wrong_slots(kind: IntentKind, values: dict) -> None:
    with pytest.raises(ValueError, match="takes exactly the slots"):
        build_intent(kind, values)


def test_build_intent_refuses_a_slot_of_the_wrong_type() -> None:
    with pytest.raises(TypeError, match="level slot takes a Percent"):
        build_intent(IntentKind.SET_VOLUME, {"level": AppId("firefox")})


@pytest.mark.parametrize("value", [0, 55, 100])
def test_percent_accepts_zero_to_one_hundred(value: int) -> None:
    assert Percent(value).value == value


@pytest.mark.parametrize("value", [-1, 101, True])
def test_percent_refuses_other_values(value: int) -> None:
    with pytest.raises(ValueError, match="whole numbers from 0 to 100"):
        Percent(value)


@pytest.mark.parametrize(
    "value", ["firefox", "org.gnome.Terminal", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]
)
def test_app_ids_accept_platform_identifiers(value: str) -> None:
    assert AppId(value).value == value


@pytest.mark.parametrize("value", ["", "-x", "a b", "a/b", "x" * 256, "fire\nfox"])
def test_app_ids_refuse_anything_else(value: str) -> None:
    with pytest.raises(ValueError, match="identifier characters"):
        AppId(value)
