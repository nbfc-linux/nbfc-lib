version = 0.1.0

PREFIX ?= /usr/local
libdir     = $(PREFIX)/lib
includedir = $(PREFIX)/include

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

clean:
	rm -f $(OBJS) libnbfc.so test/test test/test_cpp test/test_cpp98 test/smoke_fake test/*.sock test/*.pid test/*.jsonl

test: all
	./test/run_tests.sh
	./test/run_smoke.sh
	python3 ./test/test_fake_server.py

.PHONY: all install clean test