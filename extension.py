"""Vis entrypoint. The contract lives in vis_lang_interface."""

from blockether.vis import Extension

extension = Extension(
    name="vis-lang-interface",
    description="The shared contract for Vis language extensions.",
    version="5.1.0",
)
