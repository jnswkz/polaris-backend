# Báo cáo Ý tưởng và Thiết kế Sơ bộ: Hệ thống Web Map Tìm đường Thông minh TP.HCM

## 1. Tổng quan Dự án
* **Mục tiêu:** Xây dựng một ứng dụng web bản đồ hỗ trợ người dân TP.HCM tìm tuyến đường di chuyển tối ưu nhất. 
* **Cảm hứng Lõi:** Ứng dụng thuật toán tìm đường của dân làng trong Minecraft (thuật toán A*), kết hợp với việc mô hình hóa hệ thống đường phố thành đồ thị có hướng.
* **Điểm Khác biệt (USP):** Hệ thống không chỉ tìm đường ngắn nhất về mặt khoảng cách mà còn tính toán **trọng số giao thông động** dựa trên sự hiện diện của các điểm thu hút chuyến đi (POI) như chung cư, chợ, và trường học theo thời gian thực hoặc khung giờ.

---

## 2. Kiến trúc Hệ thống (System Architecture)
Hệ thống được chia thành 4 phân hệ chính:

### 2.1. Phân hệ Frontend (Giao diện Người dùng)
* Hiển thị bản đồ tương tác, cho phép người dùng chọn điểm đi (A) và điểm đến (B).
* Hiển thị các lớp dữ liệu (layers) trực quan: tuyến đường được đề xuất, vị trí các điểm kẹt xe dự kiến (trường học, chợ).
* Giao diện nhập liệu tự nhiên (Chatbox) để người dùng có thể ra lệnh tìm đường bằng văn bản.

### 2.2. Phân hệ Backend (Routing Engine & API)
* Xử lý các request tìm đường từ client.
* Chạy thuật toán A* trên đồ thị đường phố đã được nạp vào bộ nhớ.
* Tính toán và cập nhật trọng số các đoạn đường dựa trên dữ liệu POI và thời gian hiện tại.

### 2.3. Phân hệ Dữ liệu Không gian (Geospatial Database)
* Lưu trữ mạng lưới giao thông (Road Network) của TP.HCM dưới dạng Nodes (ngã tư) và Edges (đoạn đường).
* Lưu trữ tọa độ, loại hình và metadata của các POI (giờ tan tầm của trường học, khu vực họp chợ...).

### 2.4. Phân hệ AI & RAG (Trợ lý Định tuyến Thông minh)
* Sử dụng LLM và LangChain để phân tích các yêu cầu tìm đường phức tạp của người dùng.
* Xây dựng pipeline RAG (Retrieval-Augmented Generation) để tự động đọc hiểu các tin tức giao thông, sự kiện (ví dụ: cấm đường, ngập nước) và quy đổi thành điểm phạt (penalty) cập nhật vào đồ thị đường đi.

---

## 3. Thuật toán Lõi và Xử lý Trọng số

### 3.1. Thuật toán A* (A-Star)
Thuật toán tìm đường cốt lõi dựa trên hàm đánh giá:
$$f(n) = g(n) + h(n)$$
* **$g(n)$:** Chi phí thực tế từ điểm bắt đầu đến Node $n$.
* **$h(n)$:** Heuristic - Chi phí ước lượng từ Node $n$ đến đích (khoảng cách đường chim bay).

### 3.2. Hàm Chi phí Động (Dynamic Cost Function)
Chi phí để đi qua một đoạn đường $e$ tại thời điểm $t$ không chỉ là chiều dài vật lý, mà được tính bằng:
$$Weight(e, t) = Length(e) + Penalty_{POI}(e, t) + Penalty_{AI}(e)$$

* **$Length(e)$:** Chiều dài đoạn đường (mét).
* **$Penalty_{POI}(e, t)$:** Điểm phạt nếu đoạn đường $e$ nằm trong "vùng ảnh hưởng" (spatial buffer) của trường học, chợ, chung cư vào khung giờ $t$ (ví dụ: giờ cao điểm).
* **$Penalty_{AI}(e)$:** Điểm phạt động do hệ thống AI/RAG đánh giá dựa trên tin tức giao thông hiện thời.

---

## 4. Công nghệ Đề xuất (Tech Stack)

* **Frontend:** React.js / Next.js kết hợp với thư viện bản đồ `Leaflet` hoặc `Mapbox GL JS`.
* **Backend:** Python (FastAPI hoặc Flask) để dễ dàng tích hợp các thư viện xử lý dữ liệu và AI.
* **Xử lý Đồ thị & Bản đồ:** `OSMnx` và `NetworkX` (Python) để chuyển đổi dữ liệu OpenStreetMap thành đồ thị toán học. `GeoPandas` để xử lý không gian (tạo buffer zone cho POI).
* **Database:** PostgreSQL kết hợp extension `PostGIS` (chuyên dụng cho dữ liệu địa lý) và `pgRouting` (để tối ưu hóa truy vấn tìm đường trực tiếp trên DB nếu cần).
* **AI Framework:** LangChain (xử lý prompt, RAG pipeline) kết hợp với các LLM (OpenAI, Gemini, hoặc model mã nguồn mở).

---

## 5. Lộ trình Phát triển (Roadmap)

* **Giai đoạn 1 (MVP):** * Cào dữ liệu mạng lưới đường TP.HCM từ OpenStreetMap.
  * Cài đặt thành công thuật toán A* cơ bản trên đồ thị tĩnh (chỉ tính khoảng cách).
  * Vẽ đường đi lên giao diện web.
* **Giai đoạn 2 (Tích hợp POI & Không gian):** * Thu thập dữ liệu trường học, chợ, chung cư.
  * Xây dựng thuật toán tính vùng ảnh hưởng (buffer) và cộng trọng số $Penalty_{POI}$ theo khung giờ.
* **Giai đoạn 3 (Nâng cấp AI Engineer):** * Tích hợp LangChain và RAG.
  * Cho phép người dùng ra lệnh bằng ngôn ngữ tự nhiên và hệ thống tự động cập nhật trọng số từ nguồn tin tức bên ngoài.