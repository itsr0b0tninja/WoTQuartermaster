# WoTQuartermaster

Portable Windows companion for World of Tanks PC.

## A-version rebuild

A-v0.1.2 source: application, local modules and database foundations. A-v0.1.1 is the accepted private test baseline. Use the existing Alpha installation or a fresh directory, never the legacy installation. The new version creates a persistent player database and supports private local QMPACK import. It does not yet integrate with the game or provide online updates. See [database foundations](docs/alpha-database.md).

Source-only development (Python 3.12+, with PySide6 and psutil):

```text
python -m pip install -r requirements-alpha.txt
python -m unittest discover -s tests -v
python alpha_main.py --root path-to-alpha-folder
```

Install the example via Modules, then restart to activate it. See [Alpha module API](docs/alpha-module-api.md) for developer instructions. Third-party modules are opt-in, run with full application permissions, and are not sandboxed. A-v0.1.4 will introduce one-click updates and automatic relaunch. The four logging modes are Normal, Error, Debug (Alpha default), and Trace. No telemetry or game writes.

## Legacy reference

[legacy/v0.6.9](legacy/v0.6.9/) preserves the complete former repository, including its manifest, tests and workflows. Legacy updates are retired; archived workflows are not active. Historical releases and Git history are retained. The new Alpha release manifest will be introduced at the approved update milestone.
