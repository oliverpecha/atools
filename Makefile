# Unified test entrypoints; recipes delegate to ./bin/atest.
.PHONY: help test fast gates e2e domain-actl domain-router domain-fleet domain-sessions domain-bench domain-bash domain-rust

help:
	./bin/atest --help

test: fast

fast:
	./bin/atest fast

gates:
	./bin/atest gates

e2e:
	./bin/atest e2e

domain-actl:
	./bin/atest domain actl

domain-router:
	./bin/atest domain router

domain-fleet:
	./bin/atest domain fleet

domain-sessions:
	./bin/atest domain sessions

domain-bench:
	./bin/atest domain bench

domain-bash:
	./bin/atest domain bash

domain-rust:
	./bin/atest domain rust
