"""Finto modulo `streamlit` per eseguire la dashboard nei test senza browser.
Ogni widget restituisce un valore predefinito; i blocchi `with` vengono eseguiti tutti."""
import contextlib
import os
import sys
import types


class StopApp(Exception):
    pass


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Elem(_Ctx):
    calls: list = []

    def _log(self, name, *a, **k):
        Elem.calls.append(name)

    def __getattr__(self, name):
        def f(*a, **k):
            self._log(name, *a, **k)
            return None
        return f

    def radio(self, label, options, index=0, **k):
        if label == "Sezione":
            return os.environ.get("STUB_PAGE", options[0])
        return list(options)[index or 0]

    def selectbox(self, label, options, index=0, format_func=None, **k):
        options = list(options)
        if format_func:
            [format_func(o) for o in options]
        return options[index] if options else None

    def multiselect(self, label, options, **k):
        return list(options)[:1]

    def slider(self, label, *a, value=None, **k):
        if value is not None:
            return value
        return a[2] if len(a) > 2 else a[0]

    def select_slider(self, label, options, value=None, **k):
        return value if value is not None else options[0]

    def number_input(self, label, *a, value=None, **k):
        return value if value is not None else (k.get("min_value") or 0)

    def text_input(self, *a, value="", **k):
        return value if isinstance(value, str) else ""

    def button(self, *a, **k):
        return os.environ.get("STUB_BUTTON") == "1"

    def columns(self, n, **k):
        return [Elem() for _ in range(n if isinstance(n, int) else len(n))]

    def tabs(self, names):
        return [Elem() for _ in names]

    def form(self, *a, **k):
        return Elem()

    def form_submit_button(self, *a, **k):
        return os.environ.get("STUB_BUTTON") == "1"

    def expander(self, *a, **k):
        return Elem()

    def spinner(self, *a, **k):
        return _Ctx()

    def stop(self):
        raise StopApp()

    def dataframe(self, data, *a, **k):
        Elem.calls.append("dataframe")
        # forza la serializzazione come farebbe streamlit
        import pandas as pd
        if isinstance(data, pd.DataFrame):
            data.to_dict()

    def json(self, obj, **k):
        import json
        json.dumps(obj, default=str)


def cache(func=None, **k):
    if func is None:
        return lambda f: f
    return func


def install():
    mod = types.ModuleType("streamlit")
    root = Elem()
    for name in dir(Elem):
        if not name.startswith("__"):
            setattr(mod, name, getattr(root, name))
    mod.__getattr__ = lambda name: getattr(root, name)
    mod.sidebar = Elem()
    mod.session_state = {}
    mod.rerun = lambda: None
    mod.cache_resource = cache
    mod.cache_data = cache
    mod.set_page_config = lambda **k: None
    sys.modules["streamlit"] = mod
    return mod
