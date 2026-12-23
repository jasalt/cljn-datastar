{
  description = "Datastar SDK and libevent HTTP server for ClojureNative";

  inputs = {
    jank.url = "git+https://github.com/clojurenative/clojurenative.git?ref=main&submodules=1";
    # libevent must use the C library jank's JIT runs on.
    nixpkgs.follows = "jank/nixpkgs";
  };

  outputs = { self, nixpkgs, jank }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" "x86_64-darwin" ];
    in
    {
      devShells = nixpkgs.lib.genAttrs systems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          isLinux = pkgs.stdenv.hostPlatform.isLinux;
          # On macOS, Nix's libc++ headers otherwise leave future threads unknown
          # to the GC, which aborts. Drop the flag once this is fixed:
          # https://github.com/clojurenative/clojurenative/issues/1276
          compiler = jank.packages.${system}.default.overrideAttrs (old:
            pkgs.lib.optionalAttrs (!isLinux) {
              NIX_CFLAGS_COMPILE = toString [
                (old.NIX_CFLAGS_COMPILE or "")
                "-D_LIBCPP_REMOVE_TRANSITIVE_INCLUDES"
              ];
            });
        in
        {
          default = pkgs.mkShell {
            packages = [ compiler pkgs.libevent pkgs.pkg-config pkgs.python3 ];
            JANK = "${compiler}/bin/jank";
          };
        });
    };
}
