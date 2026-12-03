#!/usr/bin/env python3
"""Writes a console app with N result types, as C# 15 unions or as OneOf classes, for a Native AOT build-time repro.

The app is the shape of a typical use-case pipeline: N requests, each with its own result type
(success, a refusal, or an error), each sent through the same eight generic async pipeline steps
(`IBehaviour<TRequest, TResult>`) to its handler. The two variants differ only in how a result is declared:

  union  public readonly union GetThing0Result(GetThing0Answer, Thing0Refusal, Error) : IResult<GetThing0Result>
  oneof  public sealed class GetThing0Result : OneOfBase<GetThing0Answer, Thing0Refusal, Error>, IResult<GetThing0Result>

Usage: generate.py --variant union|oneof --count N --out DIR
"""

import argparse
import pathlib
import textwrap

# The SDK pinned by global.json next to this script; LangVersion 15 needs it (unions are released in 11.0.100).
TARGET_FRAMEWORK = "net11.0"
ONEOF_VERSION = "3.0.271"
BEHAVIOURS = 8

PROJECT = """\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>{tfm}</TargetFramework>
    <LangVersion>15.0</LangVersion>
    <Nullable>enable</Nullable>
    <ImplicitUsings>enable</ImplicitUsings>
    <PublishAot>true</PublishAot>
    <InvariantGlobalization>true</InvariantGlobalization>
    <RootNamespace>Repro</RootNamespace>
  </PropertyGroup>
{packages}</Project>
"""

ONEOF_PACKAGES = f"""\
  <ItemGroup>
    <PackageReference Include="OneOf" Version="{ONEOF_VERSION}" />
  </ItemGroup>
"""

# What both variants share: the error, the result contract, the pipeline and its eight steps.
PIPELINE = """\
namespace Repro;

using System.Diagnostics;

public sealed record Error(string Code, string Message);

public interface IRequest<TResult>
    where TResult : IResult<TResult>;

public interface IHandler<TRequest, TResult>
    where TRequest : IRequest<TResult>
    where TResult : IResult<TResult>
{
    ValueTask<TResult> Handle(TRequest request, CancellationToken cancellationToken);
}

public delegate ValueTask<TResult> Next<TResult>(CancellationToken cancellationToken);

public interface IBehaviour<TRequest, TResult>
    where TRequest : IRequest<TResult>
    where TResult : IResult<TResult>
{
    ValueTask<TResult> Handle(TRequest request, Next<TResult> next, CancellationToken cancellationToken);
}

public static class Pipeline
{
    // Every request goes through the same steps, outermost first, then its handler.
    public static ValueTask<TResult> Send<TRequest, TResult>(
        TRequest request,
        IHandler<TRequest, TResult> handler,
        CancellationToken cancellationToken
    )
        where TRequest : IRequest<TResult>
        where TResult : IResult<TResult>
    {
        IBehaviour<TRequest, TResult>[] steps =
        [
{step_list}
        ];
        Next<TResult> next = ct => handler.Handle(request, ct);
        for (var i = steps.Length - 1; i >= 0; i--)
        {
            var step = steps[i];
            var inner = next;
            next = ct => step.Handle(request, inner, ct);
        }

        return next(cancellationToken);
    }
}

{behaviours}"""

BEHAVIOUR = """\
public sealed class Step{i}<TRequest, TResult> : IBehaviour<TRequest, TResult>
    where TRequest : IRequest<TResult>
    where TResult : IResult<TResult>
{{
    public static int Failures;

    public async ValueTask<TResult> Handle(TRequest request, Next<TResult> next, CancellationToken cancellationToken)
    {{
        var started = Stopwatch.GetTimestamp();
        try
        {{
            if (cancellationToken.IsCancellationRequested)
            {{
                return TResult.Fail(new Error("cancelled", typeof(TRequest).Name));
            }}

            var result = await next(cancellationToken);
            if (result.Value is Error)
            {{
                Interlocked.Increment(ref Failures);
            }}

            return result;
        }}
        catch (InvalidOperationException e)
        {{
            return TResult.Fail(new Error("step{i}", e.Message));
        }}
        finally
        {{
            _ = Stopwatch.GetElapsedTime(started);
        }}
    }}
}}

"""

RESULT_CONTRACT = {
    # IUnion (System.Runtime.CompilerServices) is what the compiler implements on a `union`; it has `object? Value`.
    "union": """\
namespace Repro;

using System.Runtime.CompilerServices;

public interface IResult<TSelf> : IUnion
    where TSelf : IResult<TSelf>
{
    static abstract TSelf Fail(Error error);
}
""",
    # IOneOf is what OneOfBase implements; it has `object Value`.
    "oneof": """\
namespace Repro;

using OneOf;

public interface IResult<TSelf> : IOneOf
    where TSelf : IResult<TSelf>
{
    static abstract TSelf Fail(Error error);
}
""",
}


def result_type(variant: str, n: int) -> str:
    cases = f"GetThing{n}Answer, Thing{n}Refusal, Error"
    if variant == "union":
        declaration = f"""\
public readonly union GetThing{n}Result({cases}) : IResult<GetThing{n}Result>
{{
    public static GetThing{n}Result Fail(Error error) => error;
}}
"""
    else:
        declaration = f"""\
public sealed class GetThing{n}Result : OneOfBase<{cases}>, IResult<GetThing{n}Result>
{{
    private GetThing{n}Result(OneOf<{cases}> value)
        : base(value) {{ }}

    public static implicit operator GetThing{n}Result(GetThing{n}Answer value) => new(value);

    public static implicit operator GetThing{n}Result(Thing{n}Refusal value) => new(value);

    public static implicit operator GetThing{n}Result(Error value) => new(value);

    public static GetThing{n}Result Fail(Error error) => error;
}}
"""
    usings = "using OneOf;\n\n" if variant == "oneof" else ""
    return f"""\
namespace Repro.Things;

{usings}public sealed record GetThing{n}(int Id) : IRequest<GetThing{n}Result>;

public sealed record GetThing{n}Answer(int Id, string Name);

public sealed record Thing{n}Refusal(int Id);

{declaration}
public sealed class GetThing{n}Handler : IHandler<GetThing{n}, GetThing{n}Result>
{{
    public async ValueTask<GetThing{n}Result> Handle(GetThing{n} request, CancellationToken cancellationToken)
    {{
        await Task.Yield();
        return request.Id switch
        {{
            < 0 => new Error("negative", "id {n}"),
            0 => new Thing{n}Refusal(request.Id),
            _ => new GetThing{n}Answer(request.Id, "thing {n}"),
        }};
    }}
}}
"""


def program(variant: str, count: int) -> str:
    cases = "\n".join(
        f'    case {n}: Report(await Pipeline.Send(new GetThing{n}(id), new GetThing{n}Handler(), default)); break;'
        for n in range(count)
    )
    return f"""\
using Repro;
using Repro.Things;

// Every request type is sent from here, so the trimmer keeps each one's pipeline.
var which = args.Length > 0 ? int.Parse(args[0]) : 0;
var id = args.Length > 1 ? int.Parse(args[1]) : 1;
switch (which)
{{
{cases}
    default: Console.WriteLine("no such request"); break;
}}

static void Report(object? result) => Console.WriteLine(result);
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variant", choices=["union", "oneof"], required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()

    out: pathlib.Path = args.out
    (out / "Things").mkdir(parents=True, exist_ok=True)
    packages = ONEOF_PACKAGES if args.variant == "oneof" else ""
    (out / "Repro.csproj").write_text(PROJECT.format(tfm=TARGET_FRAMEWORK, packages=packages))
    steps = ",\n".join(f"            new Step{i}<TRequest, TResult>()" for i in range(BEHAVIOURS))
    behaviours = "".join(BEHAVIOUR.format(i=i) for i in range(BEHAVIOURS))
    (out / "Pipeline.cs").write_text(PIPELINE.replace("{step_list}", steps).replace("{behaviours}", behaviours))
    (out / "IResult.cs").write_text(RESULT_CONTRACT[args.variant])
    (out / "Program.cs").write_text(program(args.variant, args.count))
    for n in range(args.count):
        (out / "Things" / f"GetThing{n}.cs").write_text(result_type(args.variant, n))
    print(textwrap.dedent(f"wrote {args.count} {args.variant} results to {out}"))


if __name__ == "__main__":
    main()
