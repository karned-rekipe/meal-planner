from pathlib import Path


def test_runtime_image_embeds_the_fail_closed_surface_policy() -> None:
    dockerfile = (Path(__file__).parents[2] / "Dockerfile").read_text()

    assert "COPY --chown=app:app security/       security/" in dockerfile
