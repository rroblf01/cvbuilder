from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class StaticStorage(ManifestStaticFilesStorage):
    """Hashed static files, also inside the ``import`` statements of the editor's JavaScript modules.

    Without it, the hashed ``main.<hash>.js`` would import ``./state.js`` by its plain name and a browser
    could mix modules of two deployments.
    """

    support_js_module_import_aggregation = True
