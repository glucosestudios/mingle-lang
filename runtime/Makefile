CXX ?= g++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra
PREFIX ?= $(HOME)/.local

mbvm: mbvm.cpp
	$(CXX) $(CXXFLAGS) -o $@ $<

install: mbvm
	install -Dm755 mbvm $(PREFIX)/bin/mbvm

clean:
	rm -f mbvm
