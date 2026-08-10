/*
 * Copyright (C) 2026 The Android Open Source Project
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

#include <windows.h>
#include <winreg.h>
#include <winsock2.h>
#include <ws2tcpip.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>

#include "ETSManager.h"

static CRITICAL_SECTION g_stdout_cs;
static HANDLE g_test_event = NULL;
static SOCKET g_tcp_socket = INVALID_SOCKET;

class StringBuilder {
 public:
  explicit StringBuilder(size_t initial_cap = 256) : cap_(initial_cap), len_(0) {
    buf_ = static_cast<char*>(std::malloc(cap_));
    if (buf_) buf_[0] = '\0';
  }

  ~StringBuilder() { std::free(buf_); }

  void append(const char* str, size_t len) {
    if (!str || len == 0) return;
    ensure_capacity(len_ + len + 1);
    std::memcpy(buf_ + len_, str, len);
    len_ += len;
    buf_[len_] = '\0';
  }

  void append(const char* str) {
    if (str) append(str, std::strlen(str));
  }

  void append(char c) {
    ensure_capacity(len_ + 2);
    buf_[len_++] = c;
    buf_[len_] = '\0';
  }

  void append_int(int val) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%d", val);
    append(buf);
  }

  void append_uint(unsigned int val) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%u", val);
    append(buf);
  }

  const char* c_str() const { return buf_ ? buf_ : ""; }
  size_t length() const { return len_; }
  void clear() {
    len_ = 0;
    if (buf_) buf_[0] = '\0';
  }

 private:
  void ensure_capacity(size_t needed) {
    if (needed <= cap_) return;
    while (cap_ < needed) cap_ *= 2;
    char* new_buf = static_cast<char*>(std::realloc(buf_, cap_));
    if (!new_buf) {
      std::fprintf(stderr, "Out of memory in StringBuilder::ensure_capacity\n");
      std::free(buf_);
      buf_ = nullptr;
      std::abort();
    }
    buf_ = new_buf;
  }

  char* buf_;
  size_t cap_;
  size_t len_;
};

static bool connect_tcp_socket(const char* host, int port) {
  WSADATA wsaData;
  if (WSAStartup(MAKEWORD(2, 2), &wsaData) != 0) {
    std::fprintf(stderr, "WSAStartup failed\n");
    return false;
  }

  g_tcp_socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
  if (g_tcp_socket == INVALID_SOCKET) {
    std::fprintf(stderr, "socket creation failed\n");
    return false;
  }

  BOOL flag = TRUE;
  setsockopt(g_tcp_socket, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<char*>(&flag), sizeof(int));

  sockaddr_in clientService;
  std::memset(&clientService, 0, sizeof(clientService));
  clientService.sin_family = AF_INET;
  inet_pton(AF_INET, host, &clientService.sin_addr.s_addr);
  clientService.sin_port = htons(static_cast<u_short>(port));

  if (connect(g_tcp_socket, reinterpret_cast<SOCKADDR*>(&clientService),
              sizeof(clientService)) == SOCKET_ERROR) {
    std::fprintf(stderr, "Failed to connect to %s:%d (error: %d)\n", host, port,
                 WSAGetLastError());
    closesocket(g_tcp_socket);
    g_tcp_socket = INVALID_SOCKET;
    return false;
  }
  return true;
}

static void send_output_msg(const char* msg) {
  EnterCriticalSection(&g_stdout_cs);
  if (g_tcp_socket != INVALID_SOCKET) {
    send(g_tcp_socket, msg, static_cast<int>(std::strlen(msg)), 0);
  }
  LeaveCriticalSection(&g_stdout_cs);
}

static void read_input_line(StringBuilder& line) {
  if (g_tcp_socket == INVALID_SOCKET) {
    std::fprintf(stderr, "TCP socket is not connected\n");
    std::exit(1);
  }

  line.clear();
  char c;
  while (true) {
    int bytesReceived = recv(g_tcp_socket, &c, 1, 0);
    if (bytesReceived <= 0) {
      if (line.length() == 0) {
        std::fprintf(stderr, "TCP socket closed or error during recv\n");
        std::exit(1);
      }
      break;
    }
    if (c == '\n') {
      break;
    }
    if (c != '\r') {
      line.append(c);
    }
  }
}

static void json_escape(const char* string, StringBuilder& out) {
  if (!string || *string == '\0') return;

  // Convert Windows CP1252 string to UTF-16 wchar_t using Win32 API
  int wlen = MultiByteToWideChar(1252, 0, string, -1, nullptr, 0);
  if (wlen <= 0) return;
  wchar_t* wbuf = static_cast<wchar_t*>(std::malloc(wlen * sizeof(wchar_t)));
  if (!wbuf) return;
  MultiByteToWideChar(1252, 0, string, -1, wbuf, wlen);

  // Convert UTF-16 wchar_t to UTF-8 using Win32 API
  int ulen = WideCharToMultiByte(CP_UTF8, 0, wbuf, -1, nullptr, 0, nullptr, nullptr);
  if (ulen <= 0) {
    std::free(wbuf);
    return;
  }
  char* ubuf = static_cast<char*>(std::malloc(ulen));
  if (!ubuf) {
    std::free(wbuf);
    return;
  }
  WideCharToMultiByte(CP_UTF8, 0, wbuf, -1, ubuf, ulen, nullptr, nullptr);
  std::free(wbuf);

  for (int i = 0; ubuf[i] != '\0'; ++i) {
    char c = ubuf[i];
    switch (c) {
      case '"':
        out.append("\\\"");
        break;
      case '\\':
        out.append("\\\\");
        break;
      case '\b':
        out.append("\\b");
        break;
      case '\f':
        out.append("\\f");
        break;
      case '\n':
        out.append("\\n");
        break;
      case '\r':
        out.append("\\r");
        break;
      case '\t':
        out.append("\\t");
        break;
      default:
        if (static_cast<unsigned char>(c) < 0x20) {
          char buf[10];
          std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned char>(c));
          out.append(buf);
        } else {
          out.append(c);
        }
        break;
    }
  }
  std::free(ubuf);
}

static bool __cdecl on_device(const char* pchAddr, const char* pchName,
                                const char* pchCod) {
  (void)pchAddr;
  (void)pchName;
  (void)pchCod;
  return true;
}

static bool __cdecl on_dongle_msg(const char* message) {
  (void)message;
  return true;
}

static bool __cdecl on_use_auto_implicit_send(void) { return true; }

#define MMI_STYLE_OK_CANCEL_2 (0x11141)
#define ANSWER_BUF_SIZE 4096

static char* __cdecl on_implicit_send(char* description, UINT style) {
  {
    StringBuilder out;
    out.append("{\"type\": \"implicit_send\", \"description\": \"");
    json_escape(description, out);
    out.append("\", \"style\": ");
    out.append_uint(style);
    out.append("}\n");
    send_output_msg(out.c_str());
  }

  static char answer_buf[ANSWER_BUF_SIZE];
  static unsigned to_skip = 0;

  /* From Implicit_Send_8.0.3.pdf 3.4 MMI styles
   *
   * Note: When ImplicitSendStyle() is called with style MMI_Style_Ok_Cancel2,
   * implementation may signal the IUT the requested action after the message
   * tag is identified but it should not block in the function. Otherwise, it
   * may block PTS from progressing. Implementation should always return "OK".
   */
  if (style == MMI_STYLE_OK_CANCEL_2) {
    to_skip++;
    return const_cast<char*>("OK");
  }

  /* Skip all the answer that we ignored and read one more answer */
  StringBuilder line;
  for (unsigned i = 0; i < to_skip + 1; i++) {
    read_input_line(line);
    std::strncpy(answer_buf, line.c_str(), sizeof(answer_buf) - 1);
    answer_buf[sizeof(answer_buf) - 1] = '\0';
  }
  to_skip = 0;

  return answer_buf;
}

#define LOG_TYPE_FINAL_VERDICT (5)

static bool __cdecl on_log(const char* time, const char* description,
                            const char* message, int type, void* user) {
  (void)user;

  {
    StringBuilder out;
    out.append("{\"type\": \"log\", \"time\": \"");
    json_escape(time, out);
    out.append("\", \"description\": \"");
    json_escape(description, out);
    out.append("\", \"message\": \"");
    json_escape(message, out);
    out.append("\", \"logtype\": ");
    out.append_int(type);
    out.append("}\n");
    send_output_msg(out.c_str());
  }

  // Test ended
  if (type == LOG_TYPE_FINAL_VERDICT &&
      std::strstr(message, "VERDICT/") != nullptr) {
    if (g_test_event != NULL) {
      SetEvent(g_test_event);
    }
  }

  return true;
}

#define PORTS_CLASS_GUID "{4D36E978-E325-11CE-BFC1-08002BE10318}"

static LSTATUS register_port(const char* port) {
  char name[256];

  std::snprintf(
      name, sizeof(name),
      "System\\CurrentControlSet\\Enum\\VIRTUAL\\VID_1915&PID_521F\\%s", port);

  HKEY key;
  LSTATUS status;

  status = RegCreateKeyExA(HKEY_LOCAL_MACHINE, name, 0, nullptr,
                           REG_OPTION_NON_VOLATILE, KEY_ALL_ACCESS, nullptr,
                           &key, nullptr);
  if (status != ERROR_SUCCESS) return status;

  status = RegSetValueExA(key, "ClassGUID", 0, REG_SZ,
                          reinterpret_cast<const BYTE*>(PORTS_CLASS_GUID),
                          sizeof(PORTS_CLASS_GUID));
  if (status != ERROR_SUCCESS) {
    RegCloseKey(key);
    return status;
  }

  int len = std::snprintf(name, sizeof(name), "HCI (%s)", port);

  status = RegSetValueExA(key, "FriendlyName", 0, REG_SZ,
                          reinterpret_cast<const BYTE*>(name), len + 1);
  RegCloseKey(key);
  return status;
}

int main(int argc, char* argv[]) {
  int tcp_port = 0;
  const char* tcp_host = "127.0.0.1";
  char** clean_argv = static_cast<char**>(std::malloc(argc * sizeof(char*)));
  if (!clean_argv) return 1;
  int clean_argc = 0;
  clean_argv[clean_argc++] = argv[0];

  for (int i = 1; i < argc; i++) {
    if (std::strcmp(argv[i], "--tcp-port") == 0) {
      if (i + 1 < argc) {
        tcp_port = std::atoi(argv[++i]);
      } else {
        std::fprintf(stderr, "Error: --tcp-port requires an argument\n");
        std::free(clean_argv);
        return 1;
      }
    } else if (std::strcmp(argv[i], "--tcp-host") == 0) {
      if (i + 1 < argc) {
        tcp_host = argv[++i];
      } else {
        std::fprintf(stderr, "Error: --tcp-host requires an argument\n");
        std::free(clean_argv);
        return 1;
      }
    } else {
      clean_argv[clean_argc++] = argv[i];
    }
  }

  if (clean_argc < 4 || tcp_port <= 0) {
    std::fprintf(stderr,
                 "Usage: %s [port] [profile] [test] --tcp-port <port> "
                 "[--tcp-host <host>] [param1 value1 param1_type]...\n",
                 clean_argv[0]);
    std::free(clean_argv);
    return 1;
  }

  InitializeCriticalSection(&g_stdout_cs);

  if (!connect_tcp_socket(tcp_host, tcp_port)) {
    std::fprintf(stderr, "Failed to connect TCP socket to %s:%d\n",
                 tcp_host, tcp_port);
    DeleteCriticalSection(&g_stdout_cs);
    std::free(clean_argv);
    return 1;
  }

  char const* port = clean_argv[1];
  char const* profile = clean_argv[2];
  char const* test = clean_argv[3];

  char directory[MAX_PATH];
  DWORD dir_len = GetModuleFileNameA(nullptr, directory, sizeof(directory));
  if (dir_len == 0 || dir_len >= sizeof(directory)) {
    std::strcpy(directory, ".");
  } else {
    char* last_slash = std::strrchr(directory, '\\');
    if (!last_slash) {
      last_slash = std::strrchr(directory, '/');
    }
    if (last_slash) {
      *last_slash = '\0';
    } else {
      std::strcpy(directory, ".");
    }
  }

  bool success;

  success = RegisterProfileWithCallbacks(profile, on_use_auto_implicit_send,
                                         on_implicit_send, on_log, on_device,
                                         on_dongle_msg);
  if (!success) return 1;

  success = InitGetDevInfoWithCallbacks(directory, on_device, on_dongle_msg);
  if (!success) return 1;

  LSTATUS status = register_port(port);
  if (status != ERROR_SUCCESS) {
    std::fprintf(stderr, "Failed to register port\n");
    return 1;
  }

  SetPTSDevice(port);

  success = VerifyDongleEx();

  char addr[13];
  std::snprintf(addr, sizeof(addr), "%012llX", GetDongleBDAddress());

  char addr_msg[64];
  std::snprintf(addr_msg, sizeof(addr_msg), "{\"type\": \"addr\", \"value\": \"%s\"}\n", addr);
  send_output_msg(addr_msg);

  GetDongleDeviceInformation();

  for (int i = 4; i < clean_argc; i += 3) {
    if (i + 2 >= clean_argc) break;
    success = SetParameterEx(clean_argv[i], clean_argv[i + 1],
                             clean_argv[i + 2], profile);

    if (!success) {
      std::fprintf(stderr, "SetParameterEx failed %s %s %s\n", clean_argv[i],
                   clean_argv[i + 1], clean_argv[i + 2]);
      return 1;
    }
  }

  char implicit_send[sizeof(directory) + 20];
  std::snprintf(implicit_send, sizeof(implicit_send), "%s\\implicit_send3.dll",
                directory);

  success = InitEtsEx(profile, "C:\\workspace", implicit_send, addr);

  if (!success) {
    std::fprintf(stderr, "InitEtsEx failed\n");
    return 1;
  }

  success = InitStackEx(profile);
  if (!success) {
    std::fprintf(stderr, "InitStackEx failed\n");
    return 1;
  }

  SetPostLoggingEx(false, profile);

  g_test_event = CreateEventA(nullptr, TRUE, FALSE, nullptr);
  StartTestCaseEx(test, profile, true);
  WaitForSingleObject(g_test_event, INFINITE);
  CloseHandle(g_test_event);
  g_test_event = NULL;

  TestCaseFinishedEx(test, profile);
  ExitStackEx(profile);
  UnregisterProfileEx(profile);
  UnRegisterGetDevInfoEx();

  if (g_tcp_socket != INVALID_SOCKET) {
    closesocket(g_tcp_socket);
    WSACleanup();
  }
  DeleteCriticalSection(&g_stdout_cs);
  std::free(clean_argv);
  return 0;
}
