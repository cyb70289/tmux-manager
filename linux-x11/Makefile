PREFIX ?= $(HOME)/.local
LIBDIR := $(PREFIX)/lib/tmux-manager
BINDIR := $(PREFIX)/bin
APPDIR := $(PREFIX)/share/applications
ICONDIR := $(PREFIX)/share/icons/hicolor/scalable/apps

.PHONY: test install uninstall run

test:
	PYTHONPATH=. python3 -m unittest discover -s tests -v

install:
	@mkdir -p "$(LIBDIR)/tmux_manager" "$(LIBDIR)/resources" "$(BINDIR)" "$(APPDIR)" "$(ICONDIR)"
	@rm -rf "$(LIBDIR)/tmux_manager" "$(LIBDIR)/resources"
	@cp -R tmux_manager resources "$(LIBDIR)/"
	@install -m 755 tmux-manager "$(LIBDIR)/tmux-manager"
	@ln -sf "$(LIBDIR)/tmux-manager" "$(BINDIR)/tmux-manager"
	@install -m 644 resources/tmux-manager.svg "$(ICONDIR)/tmux-manager.svg"
	@printf '%s\n' \
		'[Desktop Entry]' \
		'Type=Application' \
		'Name=TmuxManager' \
		'Keywords=tmux;manager;ssh;terminal;' \
		'Comment=Floating X11 bar for local and remote tmux sessions in WezTerm' \
		"Exec=$(BINDIR)/tmux-manager" \
		'Terminal=false' \
		'Icon=tmux-manager' \
		'StartupWMClass=TmuxManager' \
		'Categories=System;TerminalEmulator;Utility;' \
		> "$(APPDIR)/tmux-manager.desktop"
	@chmod 644 "$(APPDIR)/tmux-manager.desktop"
	@gtk-update-icon-cache -f -t "$(PREFIX)/share/icons/hicolor" >/dev/null 2>&1 || true
	@echo "Installed to $(BINDIR)/tmux-manager"

uninstall:
	@rm -f "$(BINDIR)/tmux-manager" "$(APPDIR)/tmux-manager.desktop" "$(ICONDIR)/tmux-manager.svg"
	@rm -rf "$(LIBDIR)"
	@gtk-update-icon-cache -f -t "$(PREFIX)/share/icons/hicolor" >/dev/null 2>&1 || true
	@echo "Uninstalled TmuxManager"

run:
	./tmux-manager
