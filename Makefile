version = 1.0.0

PREFIX ?= /usr/local
libdir     = $(PREFIX)/lib
includedir = $(PREFIX)/include
bindir     = $(PREFIX)/bin

# Highest warning level we hold our own code to; -Werror keeps it that way.
# Vendored nxjson.c is built without them (-w) on purpose.
STRICT = -Wall -Wextra -Wpedantic -Werror -Wconversion -Wsign-conversion \
	-Wshadow -Wold-style-definition -Wmissing-prototypes -Wmissing-declarations \
	-Wstrict-prototypes -Wwrite-strings -Wbad-function-cast -Wcast-qual \
	-Wcast-align -Wvla -Wformat=2 -Wjump-misses-init -Wlogical-op \
	-Wnormalized=id -Wdouble-promotion -Wtrampolines
CFLAGS  = -O2 -fPIC $(STRICT)
NXFLAGS = -O2 -fPIC -w

OBJS = nbfc.o nxjson.o

all: libnbfc.so

libnbfc.so: $(OBJS)
	$(CC) -shared -o $@ $^

nbfc.o: nbfc.c nbfc.h
	$(CC) $(CFLAGS) -c nbfc.c -o $@

nxjson.o: nxjson.c nxjson.h
	$(CC) $(NXFLAGS) -c nxjson.c -o $@

install: libnbfc.so
	install -Dm 644 libnbfc.so $(DESTDIR)$(libdir)/libnbfc.so
	install -Dm 644 nbfc.h $(DESTDIR)$(includedir)/nbfc.h

# Fake client/server stack for hardware-free testing (see fake/nbfc.py):
# both are installed under their real names into $(bindir) so GUIs/scripts
# find them in PATH; the installed client locates nbfc_service next to itself.
install-fake:
	install -Dm 755 fake/nbfc.py $(DESTDIR)$(bindir)/nbfc
	install -Dm 755 fake/nbfc_service.py $(DESTDIR)$(bindir)/nbfc_service

clean:
	rm -f $(OBJS) libnbfc.so test/test test/test_cpp test/test_cpp98 test/smoke_fake test/*.sock test/*.pid test/*.jsonl

test: all
	./test/run_tests.sh
	./test/run_smoke.sh
	python3 ./test/test_fake_server.py
	python3 ./test/test_fake_client.py

.PHONY: all install install-fake clean test