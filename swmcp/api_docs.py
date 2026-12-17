"""Search the SolidWorks API: methods, parameters and constants.

Read from the type libraries installed with SolidWorks, so it always matches the user's version.
Works with SolidWorks closed.
"""
import functools
import os
import re

from .session import SolidWorksError, exe_path

TYPES = {2: "short", 3: "long", 4: "float", 5: "double", 7: "date", 8: "string", 9: "object", 11: "bool",
         12: "variant", 13: "object", 17: "byte", 20: "int64", 22: "long", 24: "void"}
BYREF = 0x4000


def _type(t):
    while isinstance(t, tuple):  # (VT_PTR or VT_ARRAY, inner) or (VT_USERDEFINED, href)
        if t[0] == 26:
            t = t[1]
        elif t[0] == 29:
            return "object/enum"
        else:
            return "array"
    return TYPES.get(t & ~BYREF, "variant") if isinstance(t, int) else "variant"


def _methods(info, interface):
    for i in range(info.GetTypeAttr().cFuncs):
        d = info.GetFuncDesc(i)
        names = info.GetNames(d.memid)
        if d.wFuncFlags & 1 or names[0].startswith("_"):  # restricted (IUnknown/IDispatch plumbing)
            continue
        kind = {1: "method", 2: "property get", 4: "property set", 8: "property set"}.get(d.invkind, "method")
        params = []
        for j, arg in enumerate(d.args):
            name = names[j + 1] if j + 1 < len(names) else "value"
            params.append(f"{name}: {_type(arg[0])}" + (" (out)" if arg[1] & 2 else ""))
        yield {"name": names[0], "interface": interface, "parameters": params,
               "signature": f"{interface}.{names[0]}({', '.join(params)}) -> {_type(d.rettype[0])} [{kind}]"}


@functools.lru_cache(maxsize=1)
def entries():
    import pythoncom
    exe = exe_path()
    if not exe:
        raise SolidWorksError("SolidWorks is not installed on this PC.")
    pythoncom.CoInitialize()
    out, seen = [], set()
    for file in ("sldworks.tlb", "swconst.tlb"):
        lib = pythoncom.LoadTypeLib(os.path.join(os.path.dirname(exe), file))
        for i in range(lib.GetTypeInfoCount()):
            info, name = lib.GetTypeInfo(i), lib.GetDocumentation(i)[0]
            attr = info.GetTypeAttr()
            if attr.typekind == 0:
                for j in range(attr.cVars):
                    v = info.GetVarDesc(j)
                    const = info.GetNames(v.memid)[0]
                    out.append({"name": const, "interface": name, "parameters": [], "signature": f"{name}.{const} = {v.value}"})
            elif attr.typekind in (3, 4) and not name.startswith("D"):
                for e in _methods(info, name):
                    if e["signature"] not in seen:
                        seen.add(e["signature"])
                        out.append(e)
    return out


def search(query, limit=8):
    """Exact names first, then prefixes, then names containing every word. 'IModelDoc2.Save3' narrows by interface."""
    owner, _, name = query.strip().lower().rpartition(".")
    words = re.findall(r"\w+", name)
    if not words:
        return []
    ranked = []
    for e in entries():
        n, where = e["name"].lower(), e["interface"].lower()
        if owner and owner not in where:
            continue
        if n == name:
            rank = 0
        elif n.startswith(words[0]) and len(words) == 1:
            rank = 1
        elif all(w in n for w in words):
            rank = 2
        elif all(w in n or w in where for w in words):
            rank = 3
        else:
            continue
        ranked.append((rank, len(n), n, e))
    ranked.sort(key=lambda r: r[:3])
    return [r[3] for r in ranked[:limit]]
