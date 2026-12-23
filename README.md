# cljn-datastar

Server-driven web UIs for [ClojureNative](https://github.com/clojurenative/clojurenative):
a [Datastar](https://data-star.dev) SDK and a small Ring-style HTTP/1.1 server on
libevent. Works on Linux and macOS.

| Namespace | What it does |
|---|---|
| `cljn-datastar.core` | Datastar events, ported from [datastar-clojure](https://github.com/starfederation/datastar-clojure) |
| `cljn-datastar.http` | HTTP server: Ring-like requests and responses, long-lived streams |
| `cljn-datastar.html` | Hiccup-style vectors to escaped HTML |

```clojure
(require '[cljn-datastar.core :as d*] '[cljn-datastar.html :as h] '[cljn-datastar.http :as http])

(defn handler [request]
  (d*/->sse-response request
    {:on-open (fn [sse]
                (d*/patch-elements! sse (h/html [:p#hello "Hello"]))
                (d*/close-sse! sse))}))

(def stop (http/run-server #'handler {:port 8080}))
(stop)
```

The server listens on `127.0.0.1` only. `:host "0.0.0.0"` opens it to the
network; it has no TLS or login.

## Try it

```sh
nix develop
./build core && ./target/core      # http://127.0.0.1:8080, from examples/hello
./build repl
```

## Use it in a project

Put `src/` on the module path and the include path, and link libevent
(`pkg-config libevent`). libevent must come from the nixpkgs that built the
compiler; `flake.nix` shows how.

## Test

```sh
./test/run             # unit, HTTP and (if installed) Datastar's SDK suite
python3 test/repl.py   # redefine, stop and restart in a real REPL
```

Extracted from cljn-datastar-demo, whose `docs/libevent.md` explains the choice
of libevent.
