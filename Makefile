SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c

REPO := /root/atools-rust
HOST_TARGET := /var/tmp/atools-rust-target
PREFLIGHT_TMP := /var/tmp/atools-rust-preflight

.PHONY: preflight measure-pod verify-wave0 check-anticheat

preflight:
	@branch="$$(git -C $(REPO) rev-parse --abbrev-ref HEAD)"; \
	[[ "$$branch" == "wip/rust-migration" ]] || { echo "FAIL: branch=$$branch (expected wip/rust-migration)" >&2; exit 1; }
	@free_gb="$$(df -BG --output=avail / | tail -n 1 | tr -dc '0-9')"; \
	(( free_gb >= 5 )) || { echo "FAIL: free disk $${free_gb}G < 5G stop-gate" >&2; exit 1; }; \
	echo "OK: branch=wip/rust-migration free_disk=$${free_gb}G"
	@[[ ! -e $(REPO)/rust/target && ! -e $(REPO)/rust/vendor ]] || { echo "FAIL: rust/target or rust/vendor exists in repo" >&2; exit 1; }
	@env -u PYTHONPATH PYTHONPATH="$(REPO)/src" REPO="$(REPO)" python3 -c 'import os, pathlib, core.duration; p = str(pathlib.Path(core.duration.__file__).resolve()); repo = os.environ["REPO"]; assert p.startswith(repo + "/src/"), p; print("OK: oracle_realpath=" + p)'
	@mkdir -p "$(PREFLIGHT_TMP)"; \
	TMPDIR="$(PREFLIGHT_TMP)" $(REPO)/rust/bin/pod-cargo metadata --no-deps --format-version 1 >/dev/null; \
	rm -rf "$(PREFLIGHT_TMP)"
	@for f in rules/git-safety.md hooks/pre-commit .cursor/skills/atools-repair/SKILL.md; do \
	  if [[ -f "$(REPO)/$$f" && -f "/root/atools/$$f" ]] && ! cmp -s "$(REPO)/$$f" "/root/atools/$$f"; then \
	    echo "WARN: SYNC drift vs /root/atools on $$f"; \
	  fi; \
	done
	@echo "PREFLIGHT_OK"

measure-pod: preflight
	@mroot="/var/tmp/atools-measure-pod-$$$$"; \
	unit="atools-measure-pod-$$$$"; \
	trap "rm -rf $$mroot /tmp/$$unit.peak" EXIT; \
	mkdir -p "$$mroot/workspace" "$$mroot/tmp"; \
	cp -a "$(REPO)/rust" "$$mroot/workspace/rust"; \
	( \
	  peak=0; \
	  for _ in $$(seq 1 1200); do \
	    if [[ -r "/sys/fs/cgroup/system.slice/$${unit}.service/memory.peak" ]]; then \
	      cur="$$(cat "/sys/fs/cgroup/system.slice/$${unit}.service/memory.peak" 2>/dev/null || echo 0)"; \
	      (( cur > peak )) && peak="$$cur"; \
	      echo "$$peak" > "/tmp/$${unit}.peak"; \
	    fi; \
	    sleep 0.5; \
	  done \
	) & \
	sampler_pid=$$!; \
	t0="$$(date +%s)"; \
	systemd-run --wait --pipe \
	  --unit="$$unit" \
	  --property=MemoryAccounting=yes \
	  --property=MemoryMax=2G \
	  --property=TasksMax=128 \
	  --property=RuntimeMaxSec=900 \
	  --property=PrivateNetwork=yes \
	  --property=ProtectSystem=strict \
	  --property=ProtectHome=yes \
	  --property=ReadWritePaths="$$mroot/tmp" \
	  --property=WorkingDirectory="$$mroot/workspace" \
	  --setenv="TMPDIR=$$mroot/tmp" \
	  -- /bin/bash -lc 'set -euo pipefail; ./rust/bin/pod-cargo clippy -p w1-probe --all-targets -- -D warnings; ./rust/bin/pod-cargo test -p w1-probe -- --test-threads=2; ./rust/bin/pod-cargo clippy -p atools-core --all-targets -- -D warnings; ./rust/bin/pod-cargo test -p atools-core -- --test-threads=2'; \
	elapsed=$$(( $$(date +%s) - t0 )); \
	kill "$$sampler_pid" 2>/dev/null || true; \
	wait "$$sampler_pid" 2>/dev/null || true; \
	peak_bytes="$$(cat "/tmp/$${unit}.peak" 2>/dev/null || echo 0)"; \
	peak_mib=$$(( peak_bytes / 1048576 )); \
	echo "MEASURE_POD_RESULT elapsed_sec=$$elapsed (gate<=540) host_cgroup_memory_peak_mib=$$peak_mib (gate<=1536) bytes=$$peak_bytes"; \
	(( elapsed <= 540 )) || { echo "FAIL: elapsed $$elapsed > 540s" >&2; exit 1; }; \
	(( peak_mib <= 1536 )) || { echo "FAIL: memory.peak $${peak_mib} MiB > 1536 MiB" >&2; exit 1; }

check-anticheat:
	@git -C $(REPO) diff --quiet -- rust/Cargo.toml rust/Cargo.lock rust/.cargo/config.toml "rust/crates/*/tests/fixtures/**" || { \
	  echo "FAIL: unauthorized edits to protected Cargo/config/fixture files" >&2; exit 1; }
	@echo "ANTICHEAT_OK"

verify-wave0: preflight check-anticheat
	@mkdir -p "$(HOST_TARGET)"
	@TMPDIR="$(HOST_TARGET)" $(REPO)/rust/bin/pod-cargo clippy -p atools-core --all-targets -- -D warnings
	@TMPDIR="$(HOST_TARGET)" $(REPO)/rust/bin/pod-cargo test -p atools-core -- --test-threads=2
