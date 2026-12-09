"""Source-checkout entry point for the packaged disposable HTTP fixture."""
from capreg.fixture_http import *
if __name__=="__main__":
    import runpy
    runpy.run_module("capreg.fixture_http",run_name="__main__")
