from catalogue.config import PROJECT_ROOT, Settings, get_settings


def test_defaults_are_sensible():
    s = Settings(_env_file=None)
    assert s.default_delay_seconds > 0
    assert s.max_images_per_product >= 1
    assert s.user_agent.startswith("Naqshkaar-Catalogue-Bot")


def test_config_dir_exists_with_required_files():
    cfg = get_settings().config_dir
    assert cfg == PROJECT_ROOT / "config"
    for name in ("categories.yaml", "category_defaults.yaml"):
        assert (cfg / name).is_file()
    assert any((cfg / "stores").glob("*.yaml"))
