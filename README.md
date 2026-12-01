# WoTQuartermaster

Portable Windows companion for World of Tanks PC.

## A-version rebuild

A-v0.1.0 source review: application shell, portable settings, background tasks and local diagnostics. No Windows executable has been built or released. Use a new installation directory, never the legacy installation. Game integration, modules, database, backups and updater are later milestones.

Source-only development (Python 3.12+, with PySide6 and psutil):

```text
python -m pip install -r requirements-alpha.txt
python -m unittest discover -s tests -v
python alpha_main.py --root path-to-new-alpha-folder
```

The four logging modes are Normal, Error, Debug (Alpha default), and Trace. No telemetry or game writes.

## Legacy reference

[legacy/v0.6.9](legacy/v0.6.9/) preserves the complete former repository, including its manifest, tests and workflows. Legacy updates are retired; archived workflows are not active. Historical releases and Git history are retained. The new Alpha manifest and release workflows will be introduced at their approved stages.
