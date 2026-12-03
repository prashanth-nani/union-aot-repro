# Union AOT build-time repro

A minimal repro: C# 15 `union` result types make a Native AOT publish much slower than the same results as OneOf classes. Context: https://github.com/dotnet/runtime/issues/137028.

- `generate.py` writes a console app with N request types, each with its own result (success, refusal or error), sent through eight generic async pipeline steps. The variants differ only in the result's declaration: `readonly union` or a `OneOfBase` class.
- `measure.py` generates one variant and size, publishes it with `PublishAot=true` and prints the publish's wall time, the `IlcCompile` and `LinkNative` target times, the peak memory and the binary size as JSON.
- `.github/workflows/spike-union-aot.yml` runs every variant and size on the CI runners and tables the results in the run's summary. Native AOT is never run locally.

Generate an app to read or build by hand:

```sh
python3 spikes/union-aot-repro/generate.py --variant union --count 50 --out /tmp/union-50
```
