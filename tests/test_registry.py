import pytest

from src.serving.registry import ModelBundle, ModelRouter


@pytest.fixture(scope="module")
def bundles(trained_model_dir):
    return (
        ModelBundle.load(trained_model_dir, "champion"),
        ModelBundle.load(trained_model_dir, "challenger"),
    )


def test_without_challenger_always_champion(bundles):
    router = ModelRouter(bundles[0])
    assert all(router.route(f"c{i}") is bundles[0] for i in range(20))


def test_share_zero_and_one(bundles):
    champ, chall = bundles
    assert ModelRouter(champ, chall, 0.0).route("x") is champ
    assert ModelRouter(champ, chall, 1.0).route("x") is chall


def test_routing_is_sticky_and_split_is_close_to_share(bundles):
    champ, chall = bundles
    router = ModelRouter(champ, chall, 0.2)
    first = [router.route(f"user-{i}") for i in range(2000)]
    assert first == [router.route(f"user-{i}") for i in range(2000)]
    share = sum(b is chall for b in first) / len(first)
    assert share == pytest.approx(0.2, abs=0.04)


def test_invalid_share_rejected(bundles):
    with pytest.raises(ValueError):
        ModelRouter(bundles[0], bundles[1], 1.5)


def test_shadow_only_for_champion(bundles):
    champ, chall = bundles
    router = ModelRouter(champ, chall, 0.0, shadow=True)
    assert router.shadow_model(champ) is chall
    assert router.shadow_model(chall) is None
    assert ModelRouter(champ, None, 0.0, shadow=True).shadow_model(champ) is None
