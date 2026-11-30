#!/usr/bin/env python3
"""Expose T3's force-stop and /clear actions as one thread-specific refresh."""

import importlib.util
import json
import mmap
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory


REFRESH_JS = """
const __t3RefreshInFlight = new Set();

function __t3RefreshTarget(ref) {
  const thread = ll(ref);
  const caps = G.get(cu.serverConfigsAtom).get(ref.environmentId)?.environment.capabilities;
  if (!thread || !thread.latestUserMessageAt || !caps?.freshContext ||
      !Js(ref.environmentId, ja)) return null;

  const active = thread.runtime?.activeRunId != null ||
    ["preparing", "starting", "running", "waiting"].includes(thread.latestRun?.status);
  if (active && (!caps.threadForceStop ||
      !G.get(__t3ThreadCommands.forceStopThread.permissionAtom(ref.environmentId)))) return null;
  return { active };
}

async function __t3RefreshAgent(ref) {
  const target = __t3RefreshTarget(ref);
  if (!target) {
    oq("Could not refresh agent", Error("This thread cannot start a fresh session here."));
    return;
  }
  const key = _r(ref);
  if (__t3RefreshInFlight.has(key)) return;
  __t3RefreshInFlight.add(key);
  try {
    const { armFreshAgentSession } = await import(THREAD_ROUTE_ASSET);
    if (target.active) {
      const result = await Te(G, __t3ThreadCommands.forceStopThread, {
        environmentId: ref.environmentId,
        input: { threadId: ref.threadId },
      }, { reportFailure: false });
      if (result._tag === "Failure") throw at(result);
    }
    armFreshAgentSession(key);
    X.add({ type: "success", title: "Fresh agent session ready",
      description: "The next message in this thread starts a fresh session." });
  } catch (error) {
    oq("Could not refresh agent", error);
  } finally {
    __t3RefreshInFlight.delete(key);
  }
}

function __t3BindRefreshAgent(router) {
  const refresh = event => {
    event.preventDefault();
    const ref = su(router.state.matches.at(-1)?.params ?? {});
    if (ref) void __t3RefreshAgent(ref);
    else oq("Could not refresh agent", Error("Open the thread to refresh first."));
  };
  window.addEventListener("t3code:refresh-agent", refresh);
  return () => window.removeEventListener("t3code:refresh-agent", refresh);
}
"""


def replace_once(source, anchor, replacement):
    if source.count(anchor) != 1:
        raise ValueError(f"expected one T3 refresh anchor: {anchor!r}")
    return source.replace(anchor, replacement, 1)


def patch_renderer(main, route, route_name):
    # Both menus use yR. Their handlers each have the scoped thread reference.
    for ref in ("e", "n"):
        call = f"yR({{canOperate:Js({ref}.environmentId,ja),"
        main = replace_once(main, call, call + f"canRefreshAgent:__t3RefreshTarget({ref})!==null,")
    rename = "{id:`rename`,label:t(J(`Rename thread`))"
    main = replace_once(main, rename, (
        "{id:`refresh-agent`,label:`Refresh agent`,icon:`refresh-cw`,"
        "disabled:!e.canRefreshAgent}," + rename
    ))
    for ref, anchor in (("e", "case`settle`:vi(e);"),
                        ("n", "case`settle`:await l(Y(J(`Failed to settle thread`))")):
        main = replace_once(main, anchor, f"case`refresh-agent`:await __t3RefreshAgent({ref});return;" + anchor)

    # The app-wide view shortcut component lives outside the sidebar, so this
    # also works when the sidebar is closed.
    setup = "function p0(){let e=(0,Q.c)(35),t=Ht(),n=Sf(),r=Tf(),i;"
    main = replace_once(main, setup, setup + "(0,Z.useEffect)(()=>__t3BindRefreshAgent(r),[r]);")

    command_import = re.search(r'import\{[^}]*\bp as (\w+)[^}]*\}from"(\./vcs-[^"]+\.js)"', route)
    arm = re.search(
        r'function (\w+)\((\w+)\)\{(\w+)\.set\((\w+),\{\.\.\.\3\.get\(\4\),\[\2\]:Date\.now\(\)\}\)\}',
        route,
    )
    if not command_import or f"{command_import[1]}.forceStopThread" not in route or not arm:
        raise ValueError("could not find T3's force-stop command or /clear handler")
    route += f"\nexport {{ {arm[1]} as armFreshAgentSession }};\n"
    commands = f'import {{p as __t3ThreadCommands}} from {json.dumps(command_import[2])};\n'
    helper = REFRESH_JS.replace("THREAD_ROUTE_ASSET", json.dumps(f"./{route_name}"))
    return main + "\n" + commands + helper, route


def patch_asar(path, asar):
    # Preserve the original payload and flags of all untouched entries.
    with path.open("rb") as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
        header, _, start = asar.read_header(data)
        files = asar.assets_dir(header)
        main_name, main = asar.find_asset(files, "main-")
        route_name, route = asar.find_asset(files, "ThreadRouteView-")

        def read(entry):
            offset = start + int(entry["offset"])
            return data[offset:offset + int(entry["size"])].decode("utf-8")

        patches = patch_renderer(read(main), read(route), route_name)
        appended = b""
        for entry, content in zip((main, route), patches):
            body = content.encode("utf-8")
            entry.update(offset=str(len(data) - start + len(appended)), size=len(body))
            asar.update_integrity(entry, body)
            appended += body

        with TemporaryDirectory(dir=path.parent) as directory:
            patched_path = Path(directory) / path.name
            with patched_path.open("wb") as output:
                output.write(asar.write_header(header))
                source.seek(start)
                shutil.copyfileobj(source, output)
                output.write(appended)
            shutil.copymode(path, patched_path)
            patched_path.replace(path)
    print(f"patch-refresh-agent: patched {main_name} and {route_name}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: patch-refresh-agent.py <app.asar> <patch-idle-only-sidebar.py>")
    spec = importlib.util.spec_from_file_location("asar", sys.argv[2])
    asar = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(asar)
    patch_asar(Path(sys.argv[1]), asar)
