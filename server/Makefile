# Copyright (C) 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

CROSS_COMPILE ?= i686-w64-mingw32-
CXX = $(CROSS_COMPILE)g++
DLLTOOL ?= $(CROSS_COMPILE)dlltool

CXXFLAGS ?= -O2 -Wall -DWIN32_LEAN_AND_MEAN -ffunction-sections -fdata-sections -fno-exceptions -fno-rtti
LDFLAGS ?= -L. -static-libgcc -Wl,--gc-sections -s
LDLIBS ?= -lETSManager -lws2_32 -ladvapi32

TARGET = server.exe
IMPLIB = libETSManager.a
DEF = ETSManager.def

all: $(TARGET)

$(DEF): ETSManager.h
	(echo LIBRARY ETSManager.dll && \
	 echo EXPORTS && \
	 grep -v 'typedef' $< | grep -E '^[a-zA-Z0-9_]+ \*?[a-zA-Z0-9_]+\(' | \
	 sed -E 's/^.*[\* ]([a-zA-Z0-9_]+)\(.*/\1/' | \
	 awk '{ print "    " $$1; print "    _" $$1 "=" $$1 }') > $@

$(IMPLIB): $(DEF)
	$(DLLTOOL) -d $< -l $@

$(TARGET): main.cc $(IMPLIB) ETSManager.h
	$(CXX) $(CXXFLAGS) main.cc $(LDFLAGS) $(LDLIBS) -o $@

clean:
	rm -f $(TARGET) $(IMPLIB) $(DEF) *.o

.PHONY: all clean
