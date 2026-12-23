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

## Design

- `cljn-datastar.html` renders Hiccup-style vectors (`[:div#id.class {:attr v} & children]`) and escapes text and attribute values; `h/raw` inserts trusted markup. It is a ~50-line subset rather than Hiccup or Chassis, which depend on JVM protocols and types.
- `cljn-datastar.core` follows the [datastar-clojure Hello World example](https://github.com/starfederation/datastar-clojure/tree/6326a636a6e087e90179ff21e89772482c10dc07/examples/hello-world). It ports the SDK's event API: `patch-elements!`, `patch-elements-seq!`, `remove-element!`, `patch-signals!`, `execute-script!`, `console-log!`, `console-error!`, `redirect!`, all options, `id`/`retry`, action helpers and `read-signals` (query for GET/DELETE, body otherwise). Script attributes and bodies are inserted verbatim, as in the SDK; the console and redirect helpers JSON-escape their argument.
- `cljn-datastar.http` converts requests to maps and accepts `{:status ... :headers ... :body ...}`. `:status` defaults to 200; a header value may be a vector, sent as repeated fields. Body is a string, a seq of strings, nil, or `(http/stream {:on-open f :on-close g :on-exception h})`; `d*/->sse-response` builds one, with the SDK's `:status`, `:headers` and callback options. Requests carry the Ring keys `:server-port`, `:server-name`, `:remote-addr`, `:scheme`, `:uri` (raw path), `:protocol` and `:query-string`. Request headers use lowercase keys, with repeats joined by `, `. `:query-params` and, for URL-encoded bodies, `:form-params` are separate; repeated names give a vector.
- `server.hpp` keeps sockets on one libevent loop. `:threads` (default 4) controls the registered application workers, not the connection count. `:max-streams` (default 2048) limits open streams; excess streams get 503 and `Retry-After: 1`. Requests are limited to 1 MiB bodies and 64 KiB headers. New work can also get 503 under queue pressure.
- `on-open` may return without closing. Call `(sse bytes)` from any thread to enqueue, `(sse)` to finish, or `http/after!` to schedule one pending continuation per stream. Sends, closes and `after!` deadlines wake the loop through a pipe and a libevent timer; libevent's close callback reports clients that leave, including idle streams. `on-close` runs on a worker after the active callback returns. Stop producing on a false send: the stream is closed or the pending plus transport-buffered data exceeded 1 MiB. A successful send means queued, not delivered.

## Video

A feed shows a video in a plain `<img>`, as MJPEG. It keeps only the newest
frame: a slow viewer skips frames instead of falling behind, and doesn't
affect the others.

```clojure
(def camera (http/feed))
(defn handler [_] (http/frames camera))   ; [:img {:src "/camera"}]
(http/publish! camera jpeg-bytes)         ; from any thread; never blocks
(http/viewers camera)                     ; 0: no need to encode
(http/close-feed! camera)
```

From C++, include `cljn_datastar/feed.hpp` and call
`cljn_datastar::publish(feed, "image/jpeg", bytes)`. Each viewer uses one
connection and counts against `:max-streams`; browsers allow about six
connections per host over HTTP/1.1. A viewer that stalled first gets the few
frames already in the socket buffers, then the current one.

## Use it in a project

Put `src/` on the module path and the include path, and link libevent
(`pkg-config libevent`). libevent must come from the nixpkgs that built the
compiler; `flake.nix` shows how.

## Test

```sh
./test/run             # unit, HTTP and (if installed) Datastar's SDK suite
python3 test/repl.py   # redefine, stop and restart in a real REPL
```

The SDK suite needs Go:

```sh
nix shell nixpkgs#go -c go install github.com/starfederation/datastar/sdk/tests/cmd/datastar-sdk-tests@latest
```

Extracted from [cljn-datastar-demo](https://github.com/jasalt/cljn-datastar-demo),
a complete example app. Its [notes](https://github.com/jasalt/cljn-datastar-demo/blob/master/docs/libevent.md)
explain the choice of libevent.

## License

[MIT](LICENSE), the same as [datastar-clojure](https://github.com/starfederation/datastar-clojure),
which `cljn-datastar.core` is ported from. Its copyright notice is included.
