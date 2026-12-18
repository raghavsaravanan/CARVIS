"""M2 B7b-2: terminology resolution with the reviewed list of B7d. Unknown or conflicting words never resolve (design review
finding 3)."""
import pytest

from brain.terms import Unresolved, merge, resolve


@pytest.mark.parametrize("text,meaning", [
    ("Wheel nut", {"component": "wheel_fastener"}), ("Lug nuts", {"component": "wheel_fastener"}),
    ("Front axle torque (N·m)", {"axle": "front", "property": "torque"}),
    ("Rear axle torque (N·m)", {"axle": "rear", "property": "torque"}),
    ("Tightening torques for installation", {"property": "torque", "operation": "installation"}),
    ("Front wheel nut installation", {"axle": "front", "component": "wheel_fastener", "operation": "installation"}),
    ("Intake manifold bolt", {"component": "intake_manifold_fastener"}), ("Torque", {"property": "torque"}),
    ("Fastener", {}), ("Wheels", {}), ("Engine", {}), ("N·m", {"property": "torque"}),
    ("Engine oil capacity", {"component": "engine_oil", "property": "fluid_capacity"}),
    ("Suspension height", {"component": "suspension_height"}),
])
def test_a_text_on_the_list_resolves(text, meaning):
    assert resolve(text) == meaning


@pytest.mark.parametrize("text", [
    "Wheel hub nut", "Brake caliper bolt", "Wheel nut, snug", "Wheel nut (first pass)", "Replacement wheel nut",
    "2.5L V6 engine", "AWD (N·m)", "Turbo", "Wheel nut M12", "Front and rear torque", "Wheel nut or drain plug",
    "Sim Sport", "Wheel nut below", "Wheel nut after", "Final torque",
])
def test_an_unknown_word_or_two_meanings_leave_it_unresolved(text):
    with pytest.raises(Unresolved) as error:
        resolve(text)
    assert text not in str(error.value)


def test_texts_that_disagree_do_not_merge():
    assert merge({"axle": "front"}, {"component": "wheel_fastener"}, {"axle": "front"}) == {
        "axle": "front", "component": "wheel_fastener"}
    with pytest.raises(Unresolved):
        merge({"component": "wheel_fastener"}, {"component": "oil_drain_plug"})
    with pytest.raises(Unresolved):
        merge({"axle": "front"}, {"axle": "rear"})
