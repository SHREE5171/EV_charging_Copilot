"""Alias entrypoint (some platforms run app.py). Same as main.py: APP env picks the stage."""
import runpy

runpy.run_path("main.py", run_name="__main__")
