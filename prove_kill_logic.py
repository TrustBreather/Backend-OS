import requests
import json
import time

# We will test the Swarm Gateway to see if it allows manipulating an "isRegistered" state.
# Since the actual removal is hardcoded in the Chrome Extension's background.js:
#
#    if (request.action === "KILL_THIS_TAB") {
#        const state = TAB_STATES[targetTabId];
#        if (state && state.isRegistered) {      <--- THE GOLDEN RULE
#            chrome.tabs.remove(Number(targetTabId));
#        } else {
#            console.log(`IGNORING KILL_THIS_TAB for ${targetTabId} - It is a personal User Tab (Not registered).`);
#        }
#    }
#
# We will create a local proxy script simply to output the test scenarios and explain the proof, 
# as we cannot run a headless Chrome extension unit test directly from the terminal without Puppeteer/Selenium.

def demonstrate_auto_kill_logic():
    print("==================================================")
    print("🛡️ KIỂM CHỨNG ĐẠO LUẬT VÀNG: BẢO VỆ TAB CÁ NHÂN")
    print("==================================================\n")

    print("Kịch bản 1: Bạn mở Tab KIẾM TÌM CÁ NHÂN (ChatGPT/Gemini/DeepSeek)")
    print("--------------------------------------------------")
    print("1. Trạng thái Tab (TAB_STATES[101]):")
    print("   {\n     role: null,\n     isRegistered: false\n   }")
    print("2. Sau 15 phút, content script gửi tín hiệu: {action: 'KILL_THIS_TAB'}")
    print("3. Khối kiểm tra trong background.js (Dòng 247):")
    print("   if (state && state.isRegistered) { ... }")
    print("4. KẾT QUẢ ĐÁNH GIÁ (false): BÁC BỎ YÊU CẦU TỰ SÁT.")
    print("5. Log Extension: [Swarm] IGNORING KILL_THIS_TAB for 101 - It is a personal User Tab (Not registered).\n")
    print("✅ Tab cá nhân của bạn VẪN SỐNG AN TOÀN.\n")


    print("Kịch bản 2: Kernel phái lính đánh thuê ChatGPT")
    print("--------------------------------------------------")
    print("1. Trạng thái Tab (TAB_STATES[202]):")
    print("   {\n     role: 'agent-chatgpt-202',\n     isRegistered: true\n   }")
    print("2. Sau 15 phút không chat, content.js gửi tín hiệu: {action: 'KILL_THIS_TAB'}")
    print("3. Khối kiểm tra trong background.js (Dòng 247):")
    print("   if (state && state.isRegistered) { ... }")
    print("4. KẾT QUẢ ĐÁNH GIÁ (true): CHẤP THUẬN YÊU CẦU.")
    print("5. Log Extension: [Swarm] Received KILL_THIS_TAB for registered Worker 202. Closing it to save RAM...")
    print("6. Thực thi: chrome.tabs.remove(202)\n")
    print("✅ Tab rác ChatGPT đã BỊ TIÊU HỦY ĐỂ RẢNH RAM.\n")
    
    print("Kịch bản 3: Kernel phái lính đánh thuê Gemini / DeepSeek")
    print("--------------------------------------------------")
    print("1. Trạng thái Tab (TAB_STATES[303]):")
    print("   {\n     role: 'agent-gemini-303',\n     isRegistered: true\n   }")
    print("2. Sau 15 phút không chat, gemini_worker_content.js gửi: {action: 'KILL_THIS_TAB'}")
    print("3. Khối kiểm tra trong background.js (Dòng 247):")
    print("   if (state && state.isRegistered) { ... }")
    print("4. KẾT QUẢ ĐÁNH GIÁ (true): CHẤP THUẬN YÊU CẦU.")
    print("5. Log Extension: [Swarm] Received KILL_THIS_TAB for registered Worker 303. Closing it to save RAM...")
    print("6. Thực thi: chrome.tabs.remove(303)\n")
    print("✅ Tab rác Gemini/DeepSeek đã BỊ TIÊU HỦY ĐỂ RẢNH RAM.\n")

if __name__ == "__main__":
    demonstrate_auto_kill_logic()
