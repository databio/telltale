# telltale traffic simulator

This folder holds a small tool that sends made-up traffic to an app with telltale installed. You can use it to try out an integration before real users arrive: it plays people in browsers, your own command-line tool, AI agents and scripts, so you can check that telltale labels and groups each one the way you expect. It uses only the Python standard library.

A scenario file says who sends traffic and what one round of it looks like. [scenarios/example.py](scenarios/example.py) is an example to copy. It calls made-up routes such as `/api/v1/search`, listed at the top of the file, so it will not match your app as it is.

## Running a scenario

First copy `scenarios/example.py` into your app's repo and change its routes to yours. Then start your app and run the scenario against its address, like this:

```bash
python sim/run.py --scenario path/to/myapp_scenario.py --base http://127.0.0.1:8000 --rounds 5
```

If you also give `--read-base` and `--read-key`, it prints the telltale summary after the run. It exits with code 1 when a step got an answer it did not expect, or when the app could not be reached. `python sim/run.py --help` lists the other options.

## Testing

The tests run the tool against a throwaway app, so they need no server. You can run them with the Python package's environment like this:

```bash
cd sim && uv run --project ../python --extra test pytest tests
```
