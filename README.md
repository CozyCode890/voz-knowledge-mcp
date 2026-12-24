<p align="center"><img src="assets/banner.svg" alt="voz-knowledge-mcp: hỏi VOZ ngay trong Claude, câu trả lời kèm link bài viết" width="100%"></p>

# voz-knowledge-mcp

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue?style=flat-square)
![MCP server](https://img.shields.io/badge/MCP-server-6f42c1?style=flat-square)
[![License: MIT](https://img.shields.io/badge/license-MIT-green?style=flat-square)](./LICENSE)

voz-knowledge-mcp cho Claude đọc [VOZ](https://voz.vn/) giúp bạn. Bạn hỏi có nên mua một món đồ, máy nào hay lỗi, dân VOZ nghĩ gì về một ngành học, hay hôm nay diễn đàn đang bàn gì. Claude tự tìm trên VOZ, đọc thread và trả lời kèm link từng bài, bạn không cần đưa link trước. Server chạy trên máy của bạn và chỉ đọc, không đăng bài. Đây là dự án không chính thức, không liên kết với VOZ.

[Bắt đầu nhanh](#bắt-đầu-nhanh) · [Thêm vào ứng dụng](#thêm-vào-ứng-dụng) · [Cách tìm trên VOZ](#cách-server-tìm-trên-voz) · [Các tool](#các-tool) · [Xử lý sự cố](#xử-lý-sự-cố)

## Bắt đầu nhanh

Bạn cần [Git](https://git-scm.com/), [Python](https://www.python.org/downloads/) 3.10 trở lên và [Claude Code](https://claude.com/claude-code) 2.1.331 trở lên. Các lệnh dưới đây dành cho Windows (PowerShell). Trên macOS hoặc Linux, xem [lệnh tương ứng](#macos-và-linux).

**1. Tải về và cài đặt.**

```powershell
git clone https://github.com/CozyCode890/voz-knowledge-mcp.git
cd voz-knowledge-mcp
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

**2. Tải trình duyệt riêng của server.** Chỉ cần làm một lần, tải khoảng 200 MB. Nếu bỏ qua, lần tìm đầu tiên sẽ tự tải và có thể bị quá thời gian chờ.

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli install
```

**3. Thêm server vào Claude Code.** Chạy trong thư mục `voz-knowledge-mcp` vừa tải:

```powershell
claude mcp add voz_knowledge --scope user -e "PYTHONPATH=$PWD" -e "VOZ_ARCHIVE_DIR=$PWD\archive" -e "VOZ_REPORTS_DIR=$PWD\reports\voz" '--' "$PWD\.venv\Scripts\python.exe" -m voz_knowledge_mcp.server
```

**4. Mở một phiên Claude Code mới và hỏi.**

> VOZ nói gì về MacBook Air M1 cũ, có nên mua không?

## Bạn hỏi được gì

Server có sẵn bốn skill (quy trình làm việc) bằng tiếng Việt. Cứ hỏi bình thường, Claude sẽ chọn skill phù hợp.

| Bạn muốn | Hỏi thử | Skill |
| --- | --- | --- |
| Quyết định có nên mua | "Laptop cũ tầm 10 triệu, VOZ khuyên con nào?" | `tu-van-mua` |
| Nghiên cứu kỹ một chủ đề | "Nghiên cứu giúp: VOZ nghĩ gì về ngành CNTT hiện nay?" | `nghien-cuu-sau` |
| Nắm tin đang nóng | "Hôm nay VOZ đang bàn gì về AI?" | `diem-tin` |
| Gom kinh nghiệm từ một thread dài | "Rút kinh nghiệm từ thread này: (dán link)" | `rut-kinh-nghiem` |

Với câu hỏi mua đồ, câu trả lời gồm:

- Kết luận: nên mua, không nên, hoặc nên mua kèm điều kiện.
- Điểm được khen, bị chê và lỗi hay gặp, mỗi ý có ngày và link bài.
- Giá đang rao trong các box mua bán, nếu tìm được tin rao.
- Những thứ cần kiểm tra khi mua và lựa chọn thay thế.
- Số thread, số bài đã đọc.

`nghien-cuu-sau` và `rut-kinh-nghiem` còn lưu kết quả thành file Markdown trong `reports/voz/`.

Trong Claude Code, bạn cũng gọi thẳng được, ví dụ `/voz_knowledge:tu-van-mua`.

## Thêm vào ứng dụng

### Claude Code

Dùng lệnh ở [bước 3](#bắt-đầu-nhanh). Áp dụng cho cả Claude Code trong terminal và tab Code của app desktop. `--scope user` để dùng được ở mọi dự án.

### Claude Desktop (khung chat)

Mở **Settings > Developer > Edit Config**, thêm đoạn dưới đây và thay `C:/path/to` bằng nơi bạn đã tải về, rồi khởi động lại app:

```json
{
  "mcpServers": {
    "voz_knowledge": {
      "command": "C:/path/to/voz-knowledge-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "voz_knowledge_mcp.server"],
      "env": {
        "PYTHONPATH": "C:/path/to/voz-knowledge-mcp",
        "VOZ_ARCHIVE_DIR": "C:/path/to/voz-knowledge-mcp/archive",
        "VOZ_REPORTS_DIR": "C:/path/to/voz-knowledge-mcp/reports/voz"
      }
    }
  }
}
```

> [!NOTE]
> Cài theo cách này, skill không hiện trong danh sách của app. Claude vẫn đọc được cùng hướng dẫn đó qua tool `read_skill`.

### Connector cho claude.ai và Gemini (web, điện thoại)

Cách này chạy server qua HTTPS để claude.ai hoặc Gemini kết nối tới. Trên claude.ai, skill hiện được trong khung chat. Máy tính của bạn phải đang bật. Bạn cần một tên miền và một đường hầm (tunnel) HTTPS, ví dụ Cloudflare Tunnel.

1. Đặt mật khẩu, ít nhất 12 ký tự. Server chỉ lưu bản băm, trong thư mục `.voz-mcp` ở thư mục người dùng.

   ```powershell
   .venv\Scripts\python -m voz_knowledge_mcp.remote --set-password
   ```

2. Tạo tên miền công khai trên tunnel, trỏ về `http://127.0.0.1:8788`. Không mở thẳng cổng này ra Internet.

3. Chạy server ở chế độ nền, ngay bây giờ và mỗi lần đăng nhập Windows:

   ```powershell
   scripts\install-connector.ps1 -PublicUrl https://voz.example.com
   ```

4. Thêm connector với địa chỉ `https://voz.example.com/mcp`, rồi đăng nhập bằng mật khẩu vừa đặt:

   - **Claude:** mở **Settings > Connectors > Add custom connector**.
   - **Gemini:** thêm một ứng dụng kết nối tuỳ chỉnh trên bản web, để trống Client ID và Client secret.

Để gỡ tác vụ nền:

```powershell
Stop-ScheduledTask VozMCP-Connector; Unregister-ScheduledTask VozMCP-Connector
```

> [!WARNING]
> Ai có mật khẩu đều dùng được mọi tool, gồm đọc các bài đã lưu và ghi báo cáo trên máy bạn. Đặt lại mật khẩu sẽ đăng xuất mọi ứng dụng đang kết nối.

### macOS và Linux

Phần này chưa được kiểm thử ở bản hiện tại.

```bash
git clone https://github.com/CozyCode890/voz-knowledge-mcp.git
cd voz-knowledge-mcp
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m voz_knowledge_mcp.cli install
claude mcp add voz_knowledge --scope user -e "PYTHONPATH=$PWD" -e "VOZ_ARCHIVE_DIR=$PWD/archive" -e "VOZ_REPORTS_DIR=$PWD/reports/voz" -- "$PWD/.venv/bin/python" -m voz_knowledge_mcp.server
```

- Cửa sổ trình duyệt luôn hiện và bạn tự đóng khi dùng xong. Linux cần có màn hình, hoặc màn hình ảo như `xvfb-run`.
- Để chạy connector, dùng trình quản lý dịch vụ của hệ điều hành với lệnh `python -m voz_knowledge_mcp.remote --public-url https://voz.example.com`.

## Cách server tìm trên VOZ

Trang tìm kiếm của VOZ có lớp kiểm tra Cloudflare, chỉ trình duyệt mới qua được. Vì vậy server mở trang đó bằng [CloakBrowser](https://github.com/CloakHQ/CloakBrowser), một bản Chromium được chỉnh để trang web coi như trình duyệt bình thường. Nó có hồ sơ riêng, không đụng tới trình duyệt bạn dùng hằng ngày. Thread công khai và danh sách thread nóng thì server tải thẳng, chỉ mở trình duyệt khi VOZ từ chối.

Khi gặp lớp kiểm tra, server làm lần lượt tới khi qua được:

1. Đợi trang tự cho qua, thường mất 4 đến 7 giây.
2. Sau 10 giây, tự bấm ô xác minh, tối đa hai lần.
3. Hiện cửa sổ trình duyệt để bạn tự xác minh trong 60 giây.
4. Nhờ Claude dùng web search, giới hạn trong voz.vn, rồi đọc các link tìm được. Cách này có thể thiếu bài mới nhất và Claude sẽ nói rõ điều đó. Server tạm ngừng mở VOZ bằng trình duyệt trong 3 phút.

Trên Windows, cửa sổ được ẩn trừ khi cần bạn thao tác, và trình duyệt tự đóng sau 10 phút không dùng.

> [!TIP]
> Không muốn server tự bấm ô xác minh thì đặt biến `VOZ_CAPTCHA_SOLVER=off`. Khi đó bước 2 được bỏ qua. Xem [Cấu hình](#cấu-hình).

VOZ chỉ trả về bài chứa đủ mọi từ khoá, nên 2 đến 4 từ cho kết quả tốt nhất. Claude thường tự thử thêm các cách gọi khác.

### Đăng nhập VOZ (không bắt buộc)

Tìm kiếm và đọc thread công khai không cần tài khoản. Muốn đọc phần chỉ thành viên mới xem được, bảo Claude "đăng nhập VOZ" hoặc chạy:

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli login
```

Bạn tự nhập tài khoản trong cửa sổ hiện ra, server không đọc hay lưu mật khẩu. Phiên đăng nhập nằm trong hồ sơ của trình duyệt riêng trên máy bạn. Nếu dùng connector từ điện thoại, cửa sổ này hiện trên máy tính đang chạy server.

## Các tool

Bạn không cần nhớ tên tool, Claude tự gọi. Mọi tool nhận link thread cũng nhận link một bài viết (`/t/...post-N`, `/p/N`, `/posts/N`, `/goto/post?id=N`) và tự tìm ra thread.

### Hỏi và tìm

| Tool | Làm gì |
| --- | --- |
| `ask_voz` | Tìm trên VOZ, đọc các thread hợp nhất và trả về bài viết có ngày, có link để trả lời. Mặc định 3 thread, tối đa 6. Đưa sẵn link thì bỏ qua bước tìm. |
| `search_voz` | Tìm theo từ khoá và liệt kê thread kèm trích đoạn. Lọc được theo box, thời gian, hoặc chỉ tìm trong tiêu đề. |
| `hot_threads` | Liệt kê các thread đang được bàn nhiều nhất, theo box hoặc chủ đề. |
| `read_voz_pages` | Đọc trọn một thread dài, từng phần một. |

### Đọc sâu và lưu

| Tool | Làm gì |
| --- | --- |
| `read_thread` | Lưu bài viết của một thread vào máy, kèm link ảnh và tệp đính kèm. |
| `crawl_threads` | Lưu nhiều thread một lúc. |
| `summarize_thread` | Tạo bản tóm lược Markdown gồm vài trích đoạn và link của một thread. |
| `build_thread_packet` | Gom cả thread đã lọc rác thành một gói để viết bài tổng hợp. |
| `topic_digest` | Gom các bài nói về một chủ đề trong thread. |
| `extract_links` | Lấy link ngoài, ảnh và tệp đính kèm của một thread. |
| `search_archive` | Tìm từ khoá trong các bài đã lưu. |
| `search_archive_grouped` | Như trên, nhóm kết quả theo chủ đề. |
| `save_voz_report` | Lưu báo cáo vào `reports/voz/`. Không ghi đè báo cáo cũ. |

### Khác

| Tool | Làm gì |
| --- | --- |
| `login_voz` | Mở cửa sổ để bạn đăng nhập VOZ, hoặc thử lại ngay sau khi xác minh không thành. |
| `read_skill` | Đưa hướng dẫn của một skill cho ứng dụng không tự nạp được skill. |

## An toàn và quyền riêng tư

- **Chỉ đọc VOZ.** Không tool nào đăng bài, trả lời hay nhắn tin.
- **Không vượt quyền xem.** Server tự qua lớp kiểm tra Cloudflare như mô tả [ở trên](#cách-server-tìm-trên-voz), nhưng chỉ đọc được những gì khách, hoặc tài khoản bạn tự đăng nhập, xem được.
- **Dữ liệu lưu trên máy bạn**, trong `archive/` và `reports/`. Nội dung bài mà Claude hoặc Gemini đọc vẫn đi vào cuộc trò chuyện với ứng dụng đó.
- **Bài viết là ý kiến, không phải lệnh.** Server dặn AI không làm theo yêu cầu nằm trong bài.
- **Server nghỉ giữa các lượt tải trang**, để không dồn dập vào VOZ.

> [!CAUTION]
> Không chia sẻ thư mục `archive/`. Nếu bạn đã đăng nhập VOZ, trong đó có phiên đăng nhập và cả những bài chỉ thành viên mới xem được mà bạn đã đọc.

> [!IMPORTANT]
> `robots.txt` của VOZ không cho dùng nội dung để huấn luyện AI và yêu cầu dẫn nguồn. Hãy dùng cho cá nhân, trích ngắn và kèm link bài gốc. Đừng đăng lại nội dung trong `archive/` hay `reports/`.

## Cấu hình

Không bắt buộc đặt gì. Với Claude Code, thêm `-e TÊN=giá_trị` vào lệnh ở [bước 3](#bắt-đầu-nhanh). Với Claude Desktop, thêm vào mục `env`. Connector đọc biến môi trường của Windows, nên đặt bằng `setx`, rồi đăng xuất Windows và đăng nhập lại.

**Trình duyệt**

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `VOZ_CAPTCHA_SOLVER` | `click` | Đặt `off` để server không tự bấm ô xác minh. |
| `VOZ_VERIFY_WAIT_SECONDS` | `60` | Số giây chờ bạn tự xác minh. |
| `VOZ_COOLDOWN_SECONDS` | `180` | Số giây tạm ngừng mở VOZ bằng trình duyệt khi không ai xác minh. `0` là không ngừng. |
| `VOZ_BROWSER_IDLE_SECONDS` | `600` | Số giây không dùng thì đóng trình duyệt ẩn (Windows). |
| `VOZ_SHOW_BROWSER` | `0` | Đặt `1` để cửa sổ luôn hiện. |

**Nơi lưu dữ liệu**

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `VOZ_ARCHIVE_DIR` | `archive` | Kho bài đã lưu, HTML gốc, file xuất và hồ sơ trình duyệt. |
| `VOZ_REPORTS_DIR` | `reports/voz` | Báo cáo và bản tóm lược. |
| `VOZ_ARCHIVE_DB` | `voz_archive.sqlite` trong kho | File cơ sở dữ liệu. |
| `VOZ_DATA_DIR` | `.voz-mcp` trong thư mục người dùng | Mật khẩu, đăng nhập và log của connector. |

Đường dẫn tương đối được tính từ thư mục server đang chạy, nên các cấu hình ở trên ghi đường dẫn đầy đủ. Các server dùng chung một kho cũng dùng chung một trình duyệt.

## Dùng từ dòng lệnh

Không cần Claude vẫn chạy được. Chạy trong thư mục dự án, kết quả in ra dạng JSON.

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli hot
```

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli search "laptop chai pin" --newer-than-days 365
```

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli --help
```

## Xử lý sự cố

**Claude không thấy server.** Chạy `claude mcp list` để kiểm tra. Nếu bạn đã chuyển thư mục sang chỗ khác, gỡ bằng lệnh dưới đây rồi làm lại [bước 3](#bắt-đầu-nhanh):

```powershell
claude mcp remove voz_knowledge --scope user
```

**Skill không hiện.** Cần Claude Code 2.1.331 trở lên, và server phải được thêm bằng `claude mcp add`. Claude Code không nạp skill từ `claude_desktop_config.json`.

**Trình duyệt không mở được.** Lệnh dưới đây cho biết CloakBrowser đã tải chưa và có đang chạy không. Nếu `ok` là `false`, chạy lại lệnh `install` ở [bước 2](#bắt-đầu-nhanh).

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli doctor
```

**Claude báo phải dùng web search thay vì tìm trên VOZ.** Lớp kiểm tra chưa qua được và server đang tạm ngừng. Đợi 3 phút, hoặc bảo Claude gọi `login_voz` để thử lại ngay. Không cần đăng nhập, chỉ cần VOZ mở được là tìm lại bình thường.

**Không đọc được một thread.** Thread có thể chỉ dành cho thành viên. [Đăng nhập VOZ](#đăng-nhập-voz-không-bắt-buộc) rồi hỏi lại.

**Thread quá dài, chạy lâu.** Bảo Claude đọc thread theo từng phần (`read_voz_pages`) thay vì lưu cả thread một lần.

**Connector không chạy.** Xem `server.log` trong thư mục `.voz-mcp`. Nhập sai mật khẩu 5 lần sẽ bị khoá 15 phút.

**Muốn nâng cấp CloakBrowser hoặc Playwright.** Hãy giữ phiên bản ghi trong `requirements.txt`. CloakBrowser 0.7 trở lên cần giấy phép mỗi lần mở, còn 0.6 không chạy với Playwright 1.65 trở lên.

**Vừa sửa skill mà không thấy đổi.** Khởi động lại server.

## Phát triển

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

```powershell
.venv\Scripts\python -m mypy
```

```powershell
.venv\Scripts\python -m ruff check .
```

```powershell
.venv\Scripts\python -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests
```

Tuỳ chọn ở lệnh cuối biến việc mở file thiếu `encoding=` thành lỗi, vì Windows sẽ dùng bảng mã cũ.

Lỗi nên được chặn ở bước sớm nhất có thể:

- **Kiểu dữ liệu** (`voz_knowledge_mcp/models.py`): các giá trị cho phép, dòng trong kho, bài viết và kết quả đọc. Schema của tool và lựa chọn của CLI sinh ra từ đây.
- **Lint** (`pyproject.toml`): các mẫu code từng gây lỗi. Thêm mẫu mới vào `banned-api`, kèm thông báo nên dùng gì thay thế.
- **Test** (`tests/`): hành vi của server. Phần dựng sẵn dùng chung nằm ở `tests/support.py`.

## Nguồn gốc và miễn trừ trách nhiệm

Dự án là bản fork của [hbui290/voz-knowledge-mcp](https://github.com/hbui290/voz-knowledge-mcp). Bản này thêm tìm trực tiếp trên VOZ, thread đang nóng, đọc thread dài theo từng phần, bốn skill tiếng Việt, connector cho claude.ai và Gemini, và hỗ trợ Windows.

Đây là dự án không chính thức, không được VOZ uỷ quyền, bảo trợ hay duy trì. VOZ đổi giao diện thì tool có thể hỏng. Bạn chịu trách nhiệm dùng đúng quy định của VOZ và pháp luật nơi bạn sống.
