// 後台擴充：各模組操作說明、清單搜尋／篩選、補齊新增／編輯／刪除
'use strict';

// ══════════════════════════════════════════════
// 1. 操作說明
// ══════════════════════════════════════════════
const ADMIN_HELP = {
  dashboard: `
    <p><b>用途：</b>一眼掌握今天（或指定日期）各空間的使用狀況與最新預約。</p>
    <ul>
      <li><b>樓層時段看板：</b>上方選日期，或按「今天」。每一格是一個時段，顏色代表已預約／清潔中／封鎖／空閒。</li>
      <li><b>點已預約的格子：</b>可審核通過、標記完成、取消預約或編輯詳細資料。（標記客人「未到」請到「預約管理」操作）</li>
      <li><b>點空閒的格子：</b>可直接「新增預約」（例如電話預約、現場客人）或「封鎖這個時段」。</li>
      <li><b>最新預約：</b>可用上方下拉選單篩選狀態與空間，按「查看全部」到預約管理。</li>
    </ul>`,
  bookings: `
    <p><b>用途：</b>查看、搜尋與處理所有預約。</p>
    <ul>
      <li><b>新增：</b>右上「＋ 新增預約」，填空間、日期、時間與聯絡人（適用電話或現場預約）。</li>
      <li><b>搜尋：</b>可輸入姓名、手機、Email 或預約編號。</li>
      <li><b>篩選：</b>依日期、狀態（待審核／已確認／已完成／已取消／未到）、空間。按「清除」回到全部。</li>
      <li><b>審核／完成／取消／編輯／刪除：</b>使用每筆右側的按鈕。取消後時段會釋出給其他客人。</li>
      <li><b>未到：</b>預約日期到了客人沒來，按紅色「未到」按鈕（今天及以前、待審核或已確認的預約才會出現）。
        <br>・會扣回這筆預約發放的點數（優惠券不退還），時段釋出，客人在「我的預約」會看到「未到」。
        <br>・同一位會員<b>當月</b>未到達設定次數（預設第 2 次）會<b>自動停用</b>預約權限（預設 60 天），並以 Email／LINE 通知客人，到期自動恢復。次數與天數在「文字內容編輯 → 預約未到自動停用」調整。
        <br>・按錯可按「取消未到」改回已確認並補回點數；但若已被自動停用，需到「會員管理」手動「解除停用」。</li>
      <li><b>匯出：</b>「⬇ 匯出 Excel」會匯出目前篩選後的結果。</li>
      <li><b>付款：</b>開啟線上付款時，金額下方會顯示「待付款／已付款」；現場收現金可按「標記已付款」，退款後按「標記退款」。</li>
    </ul>
    <p class="help-note">時段制預約（早／午／晚）會在備註顯示「[時段] …」與套用的組合優惠。</p>`,
  rooms: `
    <p><b>用途：</b>管理可預約的空間。</p>
    <ul>
      <li><b>新增：</b>「＋ 新增會議室」填名稱、類型、人數、每小時費率、照片與設備。</li>
      <li><b>編輯：</b>每張卡片的「編輯」，可設人數、照片、設備、提前預約限制、防止零碎空檔等。</li>
      <li><b>預約方式（兩個勾選，至少開一個）：</b>
        <br>☑「開放按小時預約」：客人自選幾點到幾點，依「每小時費率」計價，可設最低預約時數、清潔緩衝時間。
        <br>☑「開放時段預約」：客人只能買你設定好的時段（像早／午／晚）。兩個都勾時，前台會出現「按時段／按小時」切換。</li>
      <li><b>自訂時段：</b>在「開放時段預約」下方直接打字設定每個時段的名稱、開始、結束、價格，可「＋ 新增時段」或按 ✕ 刪除；結束時間早於開始代表跨到隔天（例 18:00–02:00）。</li>
      <li><b>組合優惠：</b>勾選哪些時段一起買、填組合價（例：早＋午 $250）。客人同時選到就自動用組合價，前台會顯示劃掉的原價。不需要的組合按 ✕ 刪除。</li>
      <li><b>沒有自訂時段的空間</b>，會使用「文字內容編輯 → 時段方案」的全站設定。</li>
      <li><b>刪除：</b>卡片上的「刪除」。已有預約的空間建議改為「停用」，保留歷史紀錄。</li>
      <li><b>搜尋／篩選：</b>上方可依名稱搜尋、依狀態篩選。</li>
    </ul>`,
  content: `
    <p><b>用途：</b>設定前台網站上的文字與功能開關。改完務必按最下方「儲存所有變更」。</p>
    <ul>
      <li><b>會員註冊欄位顯示設定：</b>可關閉 Email 或手機其中一個，但<b>不能兩個都關</b>（否則客人無法註冊，系統會擋下）。建議保留 Email，預約確認信、提醒、忘記密碼都要用到。</li>
      <li><b>網站標題：</b>「主頁 Hero 區塊 → 網站標題」是瀏覽器分頁、LINE 開啟網站時最上方顯示的名稱（未填時顯示「會議室預約系統」）。</li>
      <li><b>網站 Logo：</b>上傳正方形 Logo（至少 512×512），用於前台選單列左邊、瀏覽器分頁圖示、手機加入主畫面的圖示與後台左上角，上傳後立即生效。上傳新 Logo 會自動開啟「在前台選單列左邊顯示 Logo」，不想在選單列顯示可取消勾選（分頁圖示等不受影響）。</li>
      <li><b>主頁 Hero、聯絡資訊、預約須知：</b>直接改文字，前台即時更新。預約須知最多 10 條，留空的不顯示。</li>
      <li><b>首頁輪播照片：</b>上傳多張照片，可調整順序、刪除，改完按卡片右上「儲存」。電腦版顯示在首頁上方左側，手機版當作「您尚未登入喔！」區塊的背景，每 5 秒自動切換。建議橫式照片（約 1600×900）；沒有上傳時自動使用各空間的照片。</li>
      <li><b>時段方案：</b>設定早／午／晚等時段的時間與價格，以及組合優惠價（例：早＋午 $250）。結束時間早於開始代表跨日（18:00–02:00）。</li>
      <li><b>會員專區顯示設定：</b>每個區塊可設「所有人／僅指定會員／隱藏」。</li>
      <li><b>預約提示訊息：</b>可自訂預約失敗時跳出的文字，{start}、{min} 等會自動帶入。</li>
      <li><b>預約未到自動停用：</b>在預約管理按「未到」，當月未到達設定次數（預設 2 次）會自動停用該會員一段時間（預設 60 天，填 0＝永久），到期自動恢復。可關閉自動停用，只記錄未到。</li>
      <li><b>預約限制（防止亂訂）：</b>設定可預約的日期範圍（例如只能訂隔天），以及每位會員每月、每天、同時可保留的預約數量，防止單一會員把整個月訂完。</li>
      <li><b>預約自動化：</b>可設定新預約自動確認、使用前一天自動提醒（LINE＋Email）與提醒內容。</li>
      <li><b>SEO 與隱私權政策：</b>可關閉「允許搜尋引擎收錄」讓網站不出現在 Google 搜尋結果；設定搜尋／分享顯示的說明與圖片；編輯隱私權政策內容。</li>
      <li><b>LINE 官方帳號：</b>可關閉「預約成功後顯示加入 LINE 提示」，不引導客人加 LINE。</li>
      <li><b>AI 客服：</b>開關「AI 自動回覆」（網站與 LINE 共用）。關閉後 AI 不再自行回答，只回覆 Q&A 固定內容，其他訊息回「客服人員將盡快回覆」。</li>
      <li><b>前台功能顯示設定：</b>「顯示前台聊天助理視窗」關閉時，網站上所有客服入口（右下角按鈕、頁尾「線上客服」、會員中心「客服專區」）都會隱藏，客人也無法傳送客服訊息。</li>
    </ul>`,
  photos: `
    <p><b>用途：</b>管理各空間的照片（每間最多 5 張）。</p>
    <ul>
      <li><b>上傳：</b>點「上傳照片」或拖曳圖片。支援 JPG、PNG、GIF、WEBP、HEIC，過大的照片會自動縮小。</li>
      <li><b>封面：</b>「設封面」決定前台卡片顯示哪一張。</li>
      <li><b>首頁輪播：</b>如果「文字內容編輯 → 首頁輪播照片」沒有上傳照片，首頁上方（手機版為「您尚未登入喔！」區塊）會自動輪播這裡各空間的照片（封面優先，最多 8 張）。想放不同的照片，請到首頁輪播照片另外上傳。</li>
      <li><b>排序：</b>拖曳調整順序後按「💾 儲存排序」。</li>
      <li><b>裁切：</b>「✂ 調整範圍」可重新框選照片範圍。</li>
      <li><b>刪除：</b>照片上的「刪除」。</li>
    </ul>`,
  formfields: `
    <p><b>用途：</b>設定前台預約表單要填哪些欄位。</p>
    <ul>
      <li><b>新增：</b>「+ 新增欄位」，可選文字、下拉選單、多行文字等類型。</li>
      <li><b>編輯：</b>直接修改欄位名稱、提示文字、是否必填。</li>
      <li><b>刪除：</b>自訂欄位可刪除；系統欄位（姓名、手機、Email）無法刪除。</li>
      <li><b>排序：</b>拖曳調整。改完按「儲存變更」；「還原預設」會回到初始欄位。</li>
    </ul>`,
  blocked: `
    <p><b>用途：</b>設定空間的開放時間，以及臨時不開放的時段（公休、維修、包場）。</p>
    <ul>
      <li><b>各會議室時段設定：</b>點空間名稱，設定每週開放時段與例外日期。</li>
      <li><b>新增封鎖：</b>選日期、時間、空間（不選＝全館）與原因，按「+ 新增封鎖」。</li>
      <li><b>編輯／刪除：</b>列表每筆右側的按鈕。</li>
      <li><b>搜尋／篩選：</b>上方可依日期區間查詢，也可用關鍵字搜尋空間或原因。</li>
    </ul>`,
  lineusers: `
    <p><b>用途：</b>管理加入官方帳號的 LINE 用戶，並可發送廣播。</p>
    <ul>
      <li><b>新增：</b>用戶加官方帳號好友或用 LINE 登入網站時會自動加入；也可用「＋ 新增」手動輸入 LINE userId。</li>
      <li><b>編輯：</b>可修改顯示名稱與綁定手機。</li>
      <li><b>設為管理員：</b>管理員的 LINE 會收到每一筆新預約通知，以及網站故障、程式錯誤的系統警示（每 5 分鐘自動檢查）。</li>
      <li><b>刪除、搜尋、篩選：</b>依名稱或手機搜尋，依類型（管理員／一般）篩選。</li>
      <li><b>廣播訊息：</b>發送給所有 LINE 用戶，請謹慎使用。</li>
    </ul>`,
  members: `
    <p><b>用途：</b>管理網站會員帳號。</p>
    <ul>
      <li><b>新增：</b>「＋ 新增會員」，Email 與手機至少填一項；密碼可留空（會員可用忘記密碼或 LINE 登入）。</li>
      <li><b>搜尋／篩選：</b>依姓名、Email、手機搜尋，依狀態篩選。</li>
      <li><b>編輯：</b>修改姓名、聯絡方式、密碼；可開放「會員專區」、設定鼎極卡折扣。</li>
      <li><b>停用：</b>按「停用」可選停用天數（7 天／1 個月／2 個月／永久，或自己填天數）並填寫原因。停用期間會員無法登入與預約（網站、LINE），原因會顯示給會員看，並寄通知信。到期自動恢復，列表會顯示停用到哪一天；也可隨時按「解除停用」。</li>
      <li><b>預約未到自動停用：</b>在「預約管理」標記未到，當月達設定次數會自動停用，原因會自動寫上「○月第 N 次預約未到」。</li>
      <li><b>刪除：</b>刪除無法復原。會員<b>無法自行刪除帳號</b>（避免被停用者刪號重新註冊），客人要求刪除時由後台處理。</li>
      <li><b>會員資料欄位顯示設定：</b>控制前台會員資料頁要顯示哪些欄位。</li>
    </ul>`,
  tier: `
    <p><b>用途：</b>設定會員等級（白卡／綠卡／黑卡）的升等門檻、點數回饋、入會禮、生日禮與條款文字。</p>
    <ul>
      <li>每個區塊直接修改數值或文字，最後按「儲存所有變更」。</li>
      <li>升等提示文字可用 {gf}、{bf} 自動帶入綠卡、黑卡門檻。</li>
    </ul>`,
  redemption: `
    <p><b>用途：</b>管理點數可兌換的商品與兌換紀錄。</p>
    <ul>
      <li><b>新增／編輯／刪除商品：</b>「＋ 新增商品」，設定名稱、所需點數、庫存與圖片；列表右側可編輯或刪除。</li>
      <li><b>兌換紀錄：</b>可搜尋會員、依狀態篩選，並更新處理狀態。</li>
    </ul>`,
  coupons: `
    <p><b>用途：</b>建立與發放優惠券。</p>
    <ul>
      <li><b>新增：</b>「＋ 新增優惠券」，設定優惠碼、折扣（金額或百分比）、低消、使用次數、有效期間與適用條件。</li>
      <li><b>編輯／刪除：</b>列表右側按鈕。停用的優惠券前台無法使用。</li>
      <li><b>發放：</b>「📨 發放給所有會員」會把優惠券放進每位會員的帳戶。</li>
      <li><b>搜尋／篩選：</b>依名稱或代碼搜尋，依狀態、類型篩選。</li>
    </ul>`,
  points: `
    <p><b>用途：</b>查看與調整會員點數。</p>
    <ul>
      <li><b>手動調整：</b>輸入會員與點數（正數加點、負數扣點）及原因，按「調整」。</li>
      <li><b>點數明細：</b>可搜尋會員、依類型與日期篩選。</li>
    </ul>
    <p class="help-note">點數明細是帳務紀錄，建議用「手動調整」補正。必要時超級管理員可刪除單筆明細，刪除會同時從會員餘額沖回該筆點數。</p>`,
  consumption: `
    <p><b>用途：</b>依期間統計營收與消費明細（資料來自預約）。</p>
    <ul>
      <li><b>篩選：</b>選擇開始／結束日期與狀態。</li>
      <li><b>搜尋：</b>用上方搜尋框找姓名、空間或編號。</li>
      <li>要修改或刪除消費，請到「預約管理」處理該筆預約。</li>
    </ul>`,
  scan: `
    <p><b>用途：</b>客人到店消費時，掃會員條碼累積點數。</p>
    <ul>
      <li><b>登記消費：</b>掃描或輸入會員卡號，按「查詢」確認會員，輸入消費金額後按「✅ 確認累點」。</li>
      <li><b>累點設定：</b>設定每多少元累積 1 點，按「儲存」。</li>
      <li><b>掃碼紀錄：</b>可搜尋與重新整理。</li>
    </ul>`,
  chat: `
    <p><b>用途：</b>查看網站聊天助理的對話，必要時由真人接手。</p>
    <p class="help-note">需先在「文字內容 → 前台功能顯示設定」開啟聊天視窗，客人才能發起對話；關閉時網站不會出現任何客服入口。是否由 AI 自動回答，在「文字內容 → AI 客服」設定。</p>
    <ul>
      <li><b>篩選：</b>「進行中」「已結束」切換，並可用搜尋框找訪客名稱或內容。</li>
      <li><b>回覆：</b>點左側對話，在右側輸入訊息。「切換真人」後 AI 會暫停回覆。</li>
      <li><b>結束／刪除：</b>「結束對話」移到已結束；「刪除」會永久移除該對話與訊息。</li>
    </ul>`,
  lineqa: `
    <p><b>用途：</b>設定關鍵字自動回覆，LINE 機器人與網站聊天助理共用。</p>
    <ul>
      <li><b>新增：</b>在「新增 Q&A 自動回覆」填關鍵字（逗號分隔）與回覆內容，按「+ 新增」。也可從「範例 Q&A」套用。</li>
      <li><b>注意個資：</b>AI 客服會參考這裡的所有內容回答客人，<b>不要放私人信箱、手機等不想公開的資料</b>。可到「文字內容 → AI 客服」關閉 AI 自動回覆。</li>
      <li><b>編輯／停用／刪除：</b>列表右側按鈕。</li>
      <li><b>搜尋／篩選：</b>依關鍵字或內容搜尋，依啟用狀態篩選。</li>
    </ul>`,
  linecontent: `
    <p><b>用途：</b>修改 LINE 官方帳號自動傳送的訊息文字（歡迎訊息、選單、預約流程提示）。</p>
    <ul><li>改完各區塊後按「儲存」，之後的 LINE 訊息就會使用新文字。</li></ul>`,
  payment: `
    <p><b>用途：</b>設定線上付款（綠界）、付款方式、付款規則與退款政策。</p>
    <p><b>線上付款：</b>最上方「線上付款（綠界 ECPay）」開啟後，客人預約完需在期限內付款，逾期自動取消；可選全額或只收訂金。</p>
    <ul>
      <li><b>付款方式：</b>勾選要開放的方式，按「儲存設定」。</li>
      <li><b>付款規則：</b>「＋ 新增規則」新增；每條規則可編輯或移除。</li>
      <li><b>退款政策：</b>填寫後按「儲存付款設定」。</li>
    </ul>`,
  accounts: `
    <p><b>用途：</b>管理可以登入後台的員工帳號與權限。</p>
    <ul>
      <li><b>新增：</b>「＋ 新增帳號」，設定帳號、密碼、角色與可使用的模組。</li>
      <li><b>自動帶入權限：</b>選角色時會自動勾好該角色的預設權限，可再逐項調整；編輯舊帳號時可按「帶入角色預設」。</li>
      <li><b>權限會實際擋下操作：</b>沒勾的頁面不只看不到選單，資料也讀不到、改不了。只勾「儀表板」＝只能看；要在看板上處理預約需勾「預約管理」，封鎖時段需勾「封鎖時段」。</li>
      <li><b>會員管理的細項權限：</b>勾「會員管理」後，可再分別勾選預約記錄、新增、編輯、開放會員專區、鼎極卡、停用、刪除。都不勾＝只能看列表，Email 與手機會部分遮蔽。</li>
      <li><b>編輯／停用／刪除：</b>列表右側按鈕。離職員工建議先停用。</li>
      <li><b>搜尋／篩選：</b>依帳號或名稱搜尋，依角色、狀態篩選。</li>
    </ul>`,
  logs: `
    <p><b>用途：</b>查看後台登入紀錄，確認帳號安全。</p>
    <ul>
      <li><b>搜尋／篩選：</b>依帳號、成功／失敗、日期區間。</li>
      <li>若看到不認識的 IP 或大量失敗，請盡快更改密碼。</li>
      <li><b>寄信紀錄（頁面最下方）：</b>系統寄出的每一封信（收件人、主旨、時間、成功或失敗、觸發來源）都會記錄，可搜尋與篩選。</li>
      <li><b>後台操作紀錄（頁面下方）：</b>每位員工在後台的新增、修改、刪除都會記錄（密碼類內容自動遮蔽），可依帳號、動作、日期查詢。</li>
    </ul>
    <p class="help-note">登入紀錄是安全稽核資料，只有超級管理員能刪除（單筆或「批次刪除」某日期之前的紀錄）。</p>`,
};

(function injectStyles() {
  const st = document.createElement('style');
  st.textContent = `
    .help-box { background:#fffdf6; border:1px solid #eadfc7; border-radius:10px; margin-bottom:18px; font-size:13px; color:#4a4a4a; }
    .help-box > summary { cursor:pointer; padding:11px 16px; font-weight:600; color:#8e6a25; list-style:none; display:flex; align-items:center; gap:8px; }
    .help-box > summary::-webkit-details-marker { display:none; }
    .help-box > summary::before { content:'?'; display:inline-flex; width:18px; height:18px; border-radius:50%; background:#b8965a; color:#fff; font-size:12px; align-items:center; justify-content:center; }
    .help-box > summary::after { content:'展開 ▾'; margin-left:auto; font-weight:400; font-size:12px; color:#999; }
    .help-box[open] > summary::after { content:'收合 ▴'; }
    .help-body { padding:0 18px 14px 42px; line-height:1.8; }
    .help-body ul { margin:4px 0 4px 18px; } .help-body p { margin:4px 0; }
    .help-note { color:#8a6d2b; background:#fbf3e2; padding:6px 10px; border-radius:6px; margin-top:6px !important; }
    .lt-bar { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:12px; }
    .lt-bar input, .lt-bar select { font-size:13px; padding:6px 10px; border:1px solid #ddd; border-radius:6px; background:#fff; }
    .lt-bar input { min-width:200px; }
    .lt-count { font-size:12px; color:#999; }
    .xm-overlay { position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:3000; display:flex; align-items:center; justify-content:center; padding:20px; }
    .xm-box { background:#fff; border-radius:12px; width:100%; max-width:520px; max-height:90vh; overflow:auto; box-shadow:0 20px 50px rgba(0,0,0,.25); }
    .xm-head { padding:16px 20px; border-bottom:1px solid #eee; font-weight:700; font-size:16px; display:flex; justify-content:space-between; align-items:center; }
    .xm-body { padding:18px 20px; display:grid; grid-template-columns:1fr 1fr; gap:12px 14px; }
    .xm-body label { display:flex; flex-direction:column; gap:4px; font-size:12px; color:#777; }
    .xm-body label.full { grid-column:1/-1; }
    .xm-body input, .xm-body select, .xm-body textarea { font-size:14px; padding:8px 10px; border:1px solid #ddd; border-radius:6px; font-family:inherit; }
    .xm-err { grid-column:1/-1; color:#c44b3a; font-size:13px; display:none; }
    .xm-foot { padding:14px 20px; border-top:1px solid #eee; display:flex; justify-content:flex-end; gap:8px; }
    @media (max-width:600px){ .xm-body { grid-template-columns:1fr; } .help-body { padding-left:18px; } }
  `;
  document.head.appendChild(st);
})();

function injectHelp() {
  Object.entries(ADMIN_HELP).forEach(([id, html]) => {
    const page = document.getElementById('page-' + id);
    if (!page || page.querySelector(':scope > .help-box')) return;
    const d = document.createElement('details');
    d.className = 'help-box';
    d.innerHTML = `<summary>操作說明</summary><div class="help-body">${html}</div>`;
    page.insertBefore(d, page.firstChild);
  });
}

// ══════════════════════════════════════════════
// 2. 清單搜尋／篩選（前端即時過濾，清單重新載入後自動套用）
// ══════════════════════════════════════════════
function addListTools({ containerId, mountBefore, itemSelector, groupSelector, placeholder, filters = [] }) {
  const box = document.getElementById(containerId);
  if (!box || box.dataset.ltReady) return;
  box.dataset.ltReady = '1';
  const bar = document.createElement('div');
  bar.className = 'lt-bar';
  bar.innerHTML = `<input type="search" placeholder="${placeholder || '搜尋…'}">` +
    filters.map((f, i) => `<select data-i="${i}">${f.options.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select>`).join('') +
    `<button type="button" class="btn btn-outline btn-sm">清除</button><span class="lt-count"></span>`;
  const anchor = (mountBefore && document.querySelector(mountBefore)) || box;
  anchor.parentNode.insertBefore(bar, anchor);
  const input = bar.querySelector('input'), sels = [...bar.querySelectorAll('select')], cnt = bar.querySelector('.lt-count');
  const apply = () => {
    const q = input.value.trim().toLowerCase();
    let shown = 0, total = 0;
    box.querySelectorAll(itemSelector).forEach(el => {
      const t = el.textContent.toLowerCase();
      let ok = !q || t.includes(q);
      sels.forEach(s => { if (ok && s.value) ok = t.includes(s.value.toLowerCase()); });
      el.style.display = ok ? '' : 'none';
      total++; if (ok) shown++;
    });
    if (groupSelector) box.querySelectorAll(groupSelector).forEach(g => {
      g.style.display = [...g.querySelectorAll(itemSelector)].some(r => r.style.display !== 'none') ? '' : 'none';
    });
    cnt.textContent = (q || sels.some(s => s.value)) && total ? `顯示 ${shown} / ${total} 筆` : '';
  };
  input.addEventListener('input', apply);
  sels.forEach(s => s.addEventListener('change', apply));
  bar.querySelector('button').onclick = () => { input.value = ''; sels.forEach(s => s.value = ''); apply(); };
  new MutationObserver(apply).observe(box, { childList: true, subtree: true });
}

function setupListTools() {
  addListTools({ containerId: 'blList', itemSelector: '.bl-row', groupSelector: '.bl-group', placeholder: '搜尋空間、原因、時間…' });
  addListTools({ containerId: 'accountList', itemSelector: 'tbody tr', placeholder: '搜尋帳號或名稱…' });
  addListTools({ containerId: 'chat-session-list', itemSelector: ':scope > div[onclick]', placeholder: '搜尋訪客或訊息…' });
  addListTools({ containerId: 'cons-tbody', mountBefore: '#page-consumption table', itemSelector: 'tr', placeholder: '搜尋姓名、空間、編號…' });
  addListTools({ containerId: 'qa-list', itemSelector: ':scope > div', placeholder: '搜尋關鍵字或回覆內容…',
    filters: [{ options: [['', '全部狀態'], ['啟用中', '啟用中'], ['已停用', '已停用']] }] });
}

// ══════════════════════════════════════════════
// 3. 通用表單視窗
// ══════════════════════════════════════════════
function xmEsc(v) { return String(v ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;'); }
function openFormModal({ title, fields, submitText = '儲存', onSubmit }) {
  const ov = document.createElement('div');
  ov.className = 'xm-overlay';
  ov.innerHTML = `<div class="xm-box"><div class="xm-head">${xmEsc(title)}<button type="button" class="btn btn-outline btn-sm" data-x>×</button></div>
    <div class="xm-body">${fields.map(f => {
      const req = f.required ? ' *' : '';
      let ctl;
      if (f.type === 'select') ctl = `<select name="${f.key}">${f.options.map(([v, l]) => `<option value="${xmEsc(v)}" ${String(v) === String(f.value ?? '') ? 'selected' : ''}>${xmEsc(l)}</option>`).join('')}</select>`;
      else if (f.type === 'textarea') ctl = `<textarea name="${f.key}" rows="3" placeholder="${xmEsc(f.placeholder)}">${xmEsc(f.value)}</textarea>`;
      else ctl = `<input name="${f.key}" type="${f.type || 'text'}" value="${xmEsc(f.value)}" placeholder="${xmEsc(f.placeholder)}" ${f.type === 'time' ? 'step="1800"' : ''}>`;
      return `<label class="${f.full ? 'full' : ''}">${xmEsc(f.label)}${req}${ctl}</label>`;
    }).join('')}<div class="xm-err"></div></div>
    <div class="xm-foot"><button type="button" class="btn btn-outline" data-x>取消</button><button type="button" class="btn btn-primary" data-ok>${xmEsc(submitText)}</button></div></div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.querySelectorAll('[data-x]').forEach(b => b.onclick = close);
  ov.addEventListener('click', e => { if (e.target === ov) close(); });
  const err = ov.querySelector('.xm-err');
  ov.querySelector('[data-ok]').onclick = async (e) => {
    const vals = {};
    ov.querySelectorAll('[name]').forEach(el => vals[el.name] = el.value.trim());
    const miss = fields.find(f => f.required && !vals[f.key]);
    if (miss) { err.textContent = `請填寫「${miss.label}」`; err.style.display = 'block'; return; }
    e.target.disabled = true;
    const msg = await onSubmit(vals);
    e.target.disabled = false;
    if (msg) { err.textContent = msg; err.style.display = 'block'; } else close();
  };
}
async function xmJSON(url, method, body) {
  const res = await fetch(url, { method, headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  let d = {}; try { d = await res.json(); } catch {}
  return res.ok ? null : (d.error || '操作失敗，請稍後再試');
}
async function xmRoomOptions(withAll) {
  let rooms = (typeof allRooms !== 'undefined' && allRooms.length) ? allRooms : [];
  if (!rooms.length) { try { rooms = await (await fetch('/admin/api/rooms', { headers: H })).json(); } catch {} }
  return (withAll ? [['', '全館']] : []).concat(rooms.map(r => [r.id, r.name]));
}

// ══════════════════════════════════════════════
// 4. 補齊的新增／編輯／刪除
// ══════════════════════════════════════════════
async function openNewBookingModal() {
  const rooms = await xmRoomOptions(false);
  if (!rooms.length) { toast('請先新增空間', 'error'); return; }
  const today = new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10);
  openFormModal({
    title: '新增預約', submitText: '建立預約',
    fields: [
      { key: 'room_id', label: '空間', type: 'select', options: rooms, required: true, full: true },
      { key: 'date', label: '日期', type: 'date', value: today, required: true },
      { key: 'status', label: '狀態', type: 'select', options: [['confirmed', '已確認'], ['pending', '待審核']] },
      { key: 'start_time', label: '開始時間', type: 'time', value: '09:00', required: true },
      { key: 'end_time', label: '結束時間', type: 'time', value: '12:00', required: true },
      { key: 'name', label: '聯絡人姓名', required: true },
      { key: 'phone', label: '手機', type: 'tel', required: true },
      { key: 'email', label: 'Email', type: 'email', full: true },
      { key: 'total_price', label: '金額（留空自動計算）', type: 'number' },
      { key: 'attendees', label: '人數', type: 'number', value: '1' },
      { key: 'note', label: '備註', type: 'textarea', full: true },
    ],
    onSubmit: async v => {
      const err = await xmJSON('/admin/api/bookings', 'POST', { ...v, room_id: +v.room_id, attendees: +v.attendees || 1 });
      if (!err) { toast('預約已建立'); if (typeof loadBookings === 'function') loadBookings(); }
      return err;
    },
  });
}

function openNewMemberModal() {
  openFormModal({
    title: '新增會員', submitText: '建立會員',
    fields: [
      { key: 'name', label: '姓名', required: true, full: true },
      { key: 'email', label: 'Email', type: 'email' },
      { key: 'phone', label: '手機', type: 'tel' },
      { key: 'password', label: '密碼（選填，至少 6 碼）', type: 'password', full: true, placeholder: '留空則會員需用忘記密碼或 LINE 登入' },
    ],
    onSubmit: async v => {
      if (!v.email && !v.phone) return 'Email 與手機至少填一項';
      const err = await xmJSON('/admin/api/members', 'POST', v);
      if (!err) { toast('會員已建立'); if (typeof loadMembers === 'function') loadMembers(); if (typeof loadMemberStats === 'function') loadMemberStats(); }
      return err;
    },
  });
}

async function editBlockedSlot(id) {
  const s = (window._blSlots || []).find(x => x.id === id);
  if (!s) { toast('找不到此封鎖時段，請重新整理', 'error'); return; }
  const rooms = await xmRoomOptions(true);
  openFormModal({
    title: '編輯封鎖時段',
    fields: [
      { key: 'date', label: '日期', type: 'date', value: s.date, required: true },
      { key: 'room_id', label: '空間', type: 'select', options: rooms, value: s.room_id ?? '' },
      { key: 'start_time', label: '開始', type: 'time', value: s.start_time, required: true },
      { key: 'end_time', label: '結束', type: 'time', value: s.end_time, required: true },
      { key: 'reason', label: '原因', value: s.reason || '', full: true },
    ],
    onSubmit: async v => {
      const err = await xmJSON(`/admin/api/blocked-slots/${id}`, 'PUT', { ...v, room_id: v.room_id ? +v.room_id : null });
      if (!err) { toast('已更新'); loadBlockedSlots(); }
      return err;
    },
  });
}

function editLineUser(uid) {
  const u = (typeof _allLineUsers !== 'undefined' ? _allLineUsers : []).find(x => x.line_user_id === uid);
  if (!u) { toast('找不到此用戶，請重新整理', 'error'); return; }
  openFormModal({
    title: '編輯 LINE 用戶',
    fields: [
      { key: 'display_name', label: '顯示名稱', value: u.display_name || '', full: true },
      { key: 'phone', label: '綁定手機', type: 'tel', value: u.phone || '', full: true },
    ],
    onSubmit: async v => {
      const err = await xmJSON(`/admin/api/line-users/${encodeURIComponent(uid)}`, 'PATCH', v);
      if (!err) { toast('已更新'); loadLineUsers(); }
      return err;
    },
  });
}

async function deleteChatSession(sid) {
  if (!confirm('確定刪除這段對話？所有訊息將一併刪除，無法復原。')) return;
  const err = await xmJSON(`/admin/api/chat/sessions/${sid}`, 'DELETE');
  if (err) { toast(err, 'error'); return; }
  toast('對話已刪除');
  if (typeof _activeChatSessionId !== 'undefined' && _activeChatSessionId === sid) { location.reload(); return; }
  loadChatSessions();
}

// ── 超級管理員：刪除點數明細／登入紀錄；手動新增 LINE 用戶 ──
async function deletePointTx(id) {
  if (!confirm('確定刪除這筆點數明細？\n刪除後會同時從會員點數餘額沖回這筆點數。')) return;
  const err = await xmJSON(`/admin/api/points/transactions/${id}`, 'DELETE');
  if (err) { toast(err, 'error'); return; }
  toast('已刪除並沖回點數');
  if (typeof loadPointsPage === 'function') loadPointsPage(); else location.reload();
}
async function deleteLoginLog(id) {
  if (!confirm('確定刪除這筆登入紀錄？')) return;
  const err = await xmJSON(`/admin/api/login-logs/${id}`, 'DELETE');
  if (err) { toast(err, 'error'); return; }
  toast('已刪除'); loadLoginLogs();
}
function openBulkDeleteLogs() {
  openFormModal({
    title: '批次刪除登入紀錄', submitText: '刪除',
    fields: [{ key: 'before', label: '刪除此日期之前的所有紀錄', type: 'date', required: true, full: true }],
    onSubmit: async v => {
      if (!confirm(`確定刪除 ${v.before} 之前的所有登入紀錄？無法復原。`)) return '已取消';
      const res = await fetch('/admin/api/login-logs/bulk-delete', { method: 'POST', headers: { ...H, 'Content-Type': 'application/json' }, body: JSON.stringify({ before: v.before }) });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) return d.error || '刪除失敗';
      toast(`已刪除 ${d.deleted} 筆`); loadLoginLogs();
    },
  });
}
function openNewLineUserModal() {
  openFormModal({
    title: '新增 LINE 用戶', submitText: '新增',
    fields: [
      { key: 'line_user_id', label: 'LINE userId（U 開頭 33 碼）', required: true, full: true, placeholder: 'Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx' },
      { key: 'display_name', label: '顯示名稱' },
      { key: 'phone', label: '綁定手機', type: 'tel' },
    ],
    onSubmit: async v => {
      const err = await xmJSON('/admin/api/line-users', 'POST', v);
      if (!err) { toast('已新增'); loadLineUsers(); }
      return err;
    },
  });
}
async function detectSuperadmin() {
  try {
    const me = await (await fetch('/admin/api/me', { headers: H })).json();
    window._isSuper = me.role === 'superadmin';
  } catch { window._isSuper = false; }
  if (window._isSuper) {
    const lh = document.querySelector('#page-logs .card-head > div:last-child');
    if (lh && !lh.querySelector('[data-xl]')) lh.insertAdjacentHTML('beforeend', '<button class="btn btn-sm" data-xl style="background:var(--red-light);color:var(--red);" onclick="openBulkDeleteLogs()">批次刪除</button>');
  }
}

function addToolbarButtons() {
  const lu = document.querySelector('#page-lineusers .card-head > div:last-child');
  if (lu && !lu.querySelector('[data-xlu]')) lu.insertAdjacentHTML('beforeend', '<button class="btn btn-primary btn-sm" data-xlu onclick="openNewLineUserModal()">＋ 新增</button>');
  const bh = document.querySelector('#page-bookings .card-head');
  if (bh && !bh.querySelector('[data-xb]')) {
    bh.style.display = 'flex'; bh.style.justifyContent = 'space-between'; bh.style.alignItems = 'center';
    bh.insertAdjacentHTML('beforeend', '<button class="btn btn-primary btn-sm" data-xb onclick="openNewBookingModal()">＋ 新增預約</button>');
  }
  const ms = document.getElementById('member-search');
  if (ms && !document.querySelector('[data-xm]')) {
    ms.parentNode.insertAdjacentHTML('beforeend', '<button class="btn btn-primary btn-sm" data-xm onclick="openNewMemberModal()">＋ 新增會員</button>');
  }
}

// ══════════════════════════════════════════════
// 5. 防呆
// ══════════════════════════════════════════════
// (a) 送出資料時暫時停用按鈕，避免連點造成重複新增
(function guardDoubleSubmit() {
  const _fetch = window.fetch.bind(window);
  window.fetch = function (url, opt) {
    const method = ((opt && opt.method) || 'GET').toUpperCase();
    const btn = document.activeElement && document.activeElement.tagName === 'BUTTON' ? document.activeElement : null;
    if (method === 'GET' || !btn || btn.dataset.busy) return _fetch(url, opt);
    btn.dataset.busy = '1'; btn.disabled = true; btn.style.opacity = '.6';
    const done = () => { delete btn.dataset.busy; btn.disabled = false; btn.style.opacity = ''; };
    return _fetch(url, opt).then(r => { done(); if (r.ok) _markSaved(); return r; }, e => { done(); throw e; });
  };
})();

// (b) 設定頁有未儲存的變更時，離開前提醒
const _SETTINGS_PAGES = ['content', 'tier', 'linecontent', 'payment', 'formfields', 'members', 'scan', 'rooms'];
let _dirty = false;
function _markSaved() { _dirty = false; }
document.addEventListener('input', e => {
  const pg = e.target.closest && e.target.closest('.page');
  if (pg && _SETTINGS_PAGES.includes(pg.id.replace('page-', '')) && !e.target.closest('.lt-bar') && e.target.type !== 'search'
      && !/search|fil-|filter/i.test(e.target.id || '')) _dirty = true;
}, true);
window.addEventListener('beforeunload', e => { if (_dirty) { e.preventDefault(); e.returnValue = ''; } });
(function guardPageSwitch() {
  if (typeof showPage !== 'function') return;
  const _sp = showPage;
  window.showPage = function (id, el) {
    if (_dirty && !confirm('這一頁有尚未儲存的變更，確定要離開嗎？')) return;
    _dirty = false;
    const r = _sp(id, el);
    if (id === 'logs' && typeof loadAuditLogs === 'function') { loadAuditLogs(); loadEmailLogs(); }   // 每次進入都顯示最新紀錄
    return r;
  };
})();

// (c) 數字欄位不可輸入負數；日期欄位提醒過去日期
document.addEventListener('change', e => {
  const t = e.target;
  if (t.type === 'number' && t.value !== '' && Number(t.value) < 0 && !t.closest('#page-points')) {
    toast('此欄位不可為負數', 'error'); t.value = 0;
  }
}, true);

// ══════════════════════════════════════════════
// 6. 付款狀態（預約列表）
// ══════════════════════════════════════════════
const _PAY_LABEL = { unpaid: ['待付款', '#fbf1dc', '#8e6a25'], paid: ['已付款', '#e8f2e6', '#2e7d32'],
                     refunded: ['已退款', '#eee', '#666'], expired: ['逾期未付', '#fdecea', '#c62828'] };
function payBadge(b) {
  const l = _PAY_LABEL[b.payment_status]; if (!l) return '';
  return `<br><span style="display:inline-block;margin-top:3px;font-size:11px;padding:1px 7px;border-radius:8px;background:${l[1]};color:${l[2]};">${l[0]}${b.payment_amount ? ' $' + b.payment_amount.toLocaleString() : ''}</span>`;
}
function payActionBtn(b) {
  if (b.status === 'cancelled') return '';
  if (b.payment_status === 'paid') return `<button class="btn btn-outline btn-sm" onclick="setPayment(${b.id},'refunded')">標記退款</button>`;
  return `<button class="btn btn-outline btn-sm" onclick="setPayment(${b.id},'paid')">標記已付款</button>`;
}
async function setPayment(id, status) {
  const msg = status === 'paid' ? '確定標記為「已付款」？（例如現場收現金）待審核的預約會一併確認。' : '確定標記為「已退款」？（請先在綠界後台完成退款）';
  if (!confirm(msg)) return;
  const err = await xmJSON(`/admin/api/bookings/${id}/payment`, 'POST', { status });
  if (err) { toast(err, 'error'); return; }
  toast('已更新付款狀態'); if (typeof loadBookings === 'function') loadBookings();
}

// ══════════════════════════════════════════════
// 7. 設定卡片（直接存到網站設定）
// ══════════════════════════════════════════════
async function settingsCard({ page, title, intro, fields, before }) {
  const host = document.getElementById('page-' + page);
  if (!host || host.querySelector(`[data-card="${title}"]`)) return;
  const card = document.createElement('div');
  card.className = 'card'; card.dataset.card = title; card.style.marginBottom = '20px';
  card.innerHTML = `<div class="card-head"><div class="card-title">${title}</div><button class="btn btn-primary btn-sm" data-save>儲存</button></div>
    <div class="card-body"><div class="sc-intro" style="font-size:13px;color:var(--ink-60);margin-bottom:14px;line-height:1.7;">${intro || ''}</div>
    <div class="sc-fields" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px;"></div></div>`;
  const anchor = before ? host.querySelector(before) : null;
  if (anchor) host.insertBefore(card, anchor); else host.appendChild(card);
  let data = {};
  try { data = await (await fetch('/admin/api/site-content')).json(); } catch {}
  const box = card.querySelector('.sc-fields');
  for (const f of fields) {
    let val = data[f.key] ?? '';
    if (val === '' && f.load) val = await f.load();
    if (val === '' && f.default !== undefined) val = f.default;
    const id = 'sc-' + f.key, full = f.full ? 'grid-column:1/-1;' : '';
    let ctl;
    if (f.type === 'switch') ctl = `<label style="display:flex;gap:8px;align-items:center;cursor:pointer;font-size:14px;"><input type="checkbox" id="${id}" ${String(val) === '1' ? 'checked' : ''} style="width:18px;height:18px;accent-color:var(--teal);">${f.label}</label>`;
    else if (f.type === 'select') ctl = `<label style="font-size:12px;color:var(--ink-60);">${f.label}<select id="${id}" class="finput" style="margin-top:4px;">${f.options.map(([v, l]) => `<option value="${v}" ${String(val) === String(v) ? 'selected' : ''}>${l}</option>`).join('')}</select></label>`;
    else if (f.type === 'textarea') ctl = `<label style="font-size:12px;color:var(--ink-60);">${f.label}<textarea id="${id}" class="finput" rows="${f.rows || 4}" style="margin-top:4px;resize:vertical;">${xmEsc(val)}</textarea></label>`;
    else ctl = `<label style="font-size:12px;color:var(--ink-60);">${f.label}<input id="${id}" class="finput" type="${f.type || 'text'}" value="${xmEsc(val)}" ${f.type === 'number' ? 'min="0"' : ''} placeholder="${xmEsc(f.placeholder || '')}" style="margin-top:4px;"></label>`;
    box.insertAdjacentHTML('beforeend', `<div style="${full}">${ctl}${f.hint ? `<div style="font-size:11px;color:var(--ink-60);margin-top:4px;line-height:1.6;">${f.hint}</div>` : ''}</div>`);
  }
  card.querySelector('[data-save]').onclick = async () => {
    const payload = {};
    for (const f of fields) {
      const el = document.getElementById('sc-' + f.key);
      payload[f.key] = f.type === 'switch' ? (el.checked ? '1' : '0') : el.value.trim();
      if (f.type === 'number' && payload[f.key] !== '' && (isNaN(+payload[f.key]) || +payload[f.key] < (f.min ?? 0) || +payload[f.key] > (f.max ?? 1e9)))
        { toast(`「${f.label}」請填 ${f.min ?? 0}～${f.max ?? ''} 的數字`, 'error'); return; }
    }
    const err = await xmJSON('/admin/api/site-content', 'POST', payload);
    if (err) toast(err, 'error'); else { toast('已儲存'); if (typeof _markSaved === 'function') _markSaved(); }
  };
}

// ── 網站 Logo ──
async function setupLogoCard() {
  const host = document.getElementById('page-content');
  if (!host || host.querySelector('[data-card="網站 Logo"]')) return;
  const card = document.createElement('div');
  card.className = 'card'; card.dataset.card = '網站 Logo'; card.style.marginBottom = '20px';
  card.innerHTML = `<div class="card-head"><div class="card-title">網站 Logo</div></div>
    <div class="card-body" style="display:flex;gap:18px;align-items:center;flex-wrap:wrap;">
      <div data-prev style="width:88px;height:88px;border-radius:14px;background:#f4f1ec;border:1px solid var(--border);display:flex;align-items:center;justify-content:center;overflow:hidden;color:var(--ink-60);font-size:12px;">未上傳</div>
      <div style="flex:1;min-width:240px;">
        <div style="font-size:13px;color:var(--ink-60);line-height:1.7;margin-bottom:10px;">用於前台選單列左邊、瀏覽器分頁圖示、手機「加入主畫面」的 App 圖示，以及後台左上角。建議使用<b>正方形</b>圖片（至少 512×512），上傳後自動儲存。</div>
        <label class="btn btn-outline btn-sm" style="cursor:pointer;">上傳 Logo<input type="file" accept="image/*" data-file style="display:none;"></label>
        <span data-status style="font-size:12px;color:var(--ink-60);margin-left:8px;"></span>
        <label style="display:flex;gap:8px;align-items:center;cursor:pointer;font-size:14px;margin-top:12px;"><input type="checkbox" data-nav style="width:18px;height:18px;accent-color:var(--teal);">在前台選單列左邊顯示 Logo</label>
        <div style="font-size:11px;color:var(--ink-60);margin-top:4px;">上傳新 Logo 時會自動開啟；勾選後立即生效。</div>
      </div></div>`;
  const anchor = host.querySelector(':scope > .help-box + *');
  if (anchor) host.insertBefore(card, anchor); else host.appendChild(card);
  const prev = card.querySelector('[data-prev]'), st = card.querySelector('[data-status]');
  const show = u => { if (u) prev.innerHTML = `<img src="${xmEsc(u)}" style="width:100%;height:100%;object-fit:contain;">`; };
  const nav = card.querySelector('[data-nav]');
  try { const sc = await (await fetch('/admin/api/site-content', { headers: H })).json(); show(sc.logo_url); nav.checked = sc.show_nav_logo === '1'; } catch {}
  nav.onchange = async () => {
    const err = await xmJSON('/admin/api/site-content', 'POST', { show_nav_logo: nav.checked ? '1' : '0' });
    if (err) { toast(err, 'error'); nav.checked = !nav.checked; } else toast(nav.checked ? '選單列已顯示 Logo' : '選單列已隱藏 Logo');
  };
  card.querySelector('[data-file]').onchange = async e => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    st.textContent = '上傳中…';
    const fd = new FormData(); fd.append('photo', f);
    try {
      const r = await fetch('/admin/api/site-logo', { method: 'POST', headers: H, body: fd });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || '上傳失敗');
      show(d.logo_url); if (typeof applyLogo === 'function') applyLogo(d.logo_url);
      if (!nav.checked && !(await xmJSON('/admin/api/site-content', 'POST', { show_nav_logo: '1' }))) nav.checked = true;
      st.textContent = '✓ 已更新'; toast('Logo 已更新');
    } catch (err) { st.textContent = ''; toast(err.message || '上傳失敗', 'error'); }
  };
}

// ── 首頁輪播照片 ──
async function setupHeroSlidesCard() {
  const host = document.getElementById('page-content');
  if (!host || host.querySelector('[data-card="首頁輪播照片"]')) return;
  const card = document.createElement('div');
  card.className = 'card'; card.dataset.card = '首頁輪播照片'; card.style.marginBottom = '20px';
  card.innerHTML = `<div class="card-head"><div class="card-title">首頁輪播照片</div><button class="btn btn-primary btn-sm" data-save>儲存</button></div>
    <div class="card-body"><div style="font-size:13px;color:var(--ink-60);margin-bottom:14px;line-height:1.7;">
      電腦版顯示在首頁上方左側（「立即預約空間」那一區），手機版顯示在「您尚未登入喔！」區塊的背景，每 5 秒自動切換。建議使用橫式照片（約 1600×900）。沒有上傳時，會自動使用各空間的照片輪播。</div>
      <div data-list style="display:flex;flex-wrap:wrap;gap:12px;margin-bottom:14px;"></div>
      <label class="btn btn-outline btn-sm" style="cursor:pointer;">＋ 上傳照片<input type="file" accept="image/*" multiple data-file style="display:none;"></label>
      <span data-status style="font-size:12px;color:var(--ink-60);margin-left:8px;"></span></div>`;
  const anchor = host.querySelector(':scope > .help-box + *');
  if (anchor) host.insertBefore(card, anchor); else host.appendChild(card);
  let urls = [];
  try { urls = JSON.parse((await (await fetch('/admin/api/site-content', { headers: H })).json()).hero_slides || '[]') || []; } catch { urls = []; }
  const list = card.querySelector('[data-list]');
  const render = () => {
    list.innerHTML = urls.length ? urls.map((u, i) => `<div style="position:relative;width:160px;">
        <img src="${xmEsc(u)}" style="width:160px;height:90px;object-fit:cover;border-radius:8px;border:1px solid var(--border);">
        <div style="display:flex;gap:4px;margin-top:4px;">
          <button class="btn btn-outline btn-sm" data-mv="${i},-1" ${i ? '' : 'disabled'}>←</button>
          <button class="btn btn-outline btn-sm" data-mv="${i},1" ${i < urls.length - 1 ? '' : 'disabled'}>→</button>
          <button class="btn btn-sm" data-del="${i}" style="background:#fff0ee;color:var(--red);border:1px solid #ffcdd2;margin-left:auto;">刪除</button>
        </div></div>`).join('') : '<div style="font-size:13px;color:var(--ink-60);">尚未上傳照片</div>';
    list.querySelectorAll('[data-mv]').forEach(b => b.onclick = () => { const [i, d] = b.dataset.mv.split(',').map(Number); [urls[i], urls[i + d]] = [urls[i + d], urls[i]]; render(); });
    list.querySelectorAll('[data-del]').forEach(b => b.onclick = () => { urls.splice(+b.dataset.del, 1); render(); });
  };
  render();
  const st = card.querySelector('[data-status]');
  card.querySelector('[data-file]').onchange = async e => {
    const files = [...e.target.files]; e.target.value = '';
    for (let k = 0; k < files.length; k++) {
      st.textContent = `上傳中 ${k + 1}/${files.length}…`;
      const fd = new FormData(); fd.append('photo', files[k]);
      try {
        const r = await fetch('/admin/api/upload-photo', { method: 'POST', headers: H, body: fd });
        const d = await r.json();
        if (r.ok && d.photo_url) urls.push(d.photo_url); else toast(d.error || '上傳失敗', 'error');
      } catch { toast('上傳失敗', 'error'); }
    }
    st.textContent = files.length ? '上傳完成，記得按「儲存」' : '';
    render();
  };
  card.querySelector('[data-save]').onclick = async () => {
    const err = await xmJSON('/admin/api/site-content', 'POST', { hero_slides: JSON.stringify(urls) });
    if (err) toast(err, 'error'); else { toast('已儲存'); st.textContent = ''; }
  };
}

async function setupSettingsCards() {
  setupLogoCard();
  setupHeroSlidesCard();
  let pay = {};
  try { pay = await (await fetch('/admin/api/payment-status')).json(); } catch {}
  settingsCard({
    page: 'payment', title: '線上付款（綠界 ECPay）',
    intro: (pay.test_mode ? '<span style="background:#fff4e5;color:#8e6a25;padding:3px 8px;border-radius:6px;">目前為「測試模式」（綠界測試商店，不會真的扣款）。正式收款請提供綠界商店代號與金鑰給系統管理員設定。</span><br>' : '<span style="background:#e8f5e9;color:#2e7d32;padding:3px 8px;border-radius:6px;">正式收款中（商店代號 ' + (pay.merchant_id || '') + '）</span><br>') +
      '開啟後，客人預約完會先前往綠界付款，付款完成才成立並發送確認通知；逾期未付款自動取消並釋出時段。現場收現金的預約可在「預約管理」按「標記已付款」。',
    before: ':scope > .card',
    fields: [
      { key: 'payment_online_enabled', label: '開啟線上付款', type: 'switch', default: '0', full: true },
      { key: 'payment_amount_mode', label: '收款方式', type: 'select', options: [['full', '全額付款'], ['deposit', '只收訂金']], default: 'full' },
      { key: 'payment_deposit_percent', label: '訂金比例（%）', type: 'number', default: '30', min: 1, max: 100, hint: '收款方式為「只收訂金」時使用' },
      { key: 'payment_timeout_minutes', label: '付款期限（分鐘）', type: 'number', default: '30', min: 10, max: 1440, hint: '超過期限未付款會自動取消預約' },
      { key: 'payment_choose', label: '付款方式', type: 'select', options: [['Credit', '信用卡'], ['ALL', '全部（信用卡、ATM、超商代碼等）']], default: 'Credit', hint: 'ATM／超商代碼需較長付款期限' },
    ],
  });
  settingsCard({
    page: 'content', title: '預約自動化',
    intro: '設定新預約是否直接成立，以及使用前一天自動提醒客人（LINE＋Email）。',
    before: ':scope > .help-box + *',
    fields: [
      { key: 'auto_confirm', label: '新預約自動確認（不需人工審核）', type: 'switch', default: '0', full: true, hint: '開啟線上付款時，以「付款完成」為準自動確認' },
      { key: 'reminder_enabled', label: '使用前一天自動提醒', type: 'switch', default: '1', full: true, hint: '每天上午 10 點寄出隔天預約的提醒' },
      { key: 'reminder_text', label: '提醒內容', type: 'textarea', full: true, rows: 4,
        default: '【預約提醒】您明天（{date}）有一筆預約：\n{room}｜{time}\n預約編號：{number}\n如需取消請提前告知，期待您的光臨！',
        hint: '可用變數：{name} 姓名、{date} 日期、{room} 空間、{time} 時段、{number} 預約編號' },
    ],
  });
  settingsCard({
    page: 'content', title: '預約限制（防止亂訂）',
    intro: '限制客人自己在網站與 LINE 預約（後台代客建立的預約不受限制）。<b>每一項填 0 ＝ 不限制。</b>同一位會員以手機、Email、LINE 帳號辨識，已取消的預約不計。<br>例：「只能訂隔天」＝最早 1、最晚 1；「最多預約一週內、同時只能保留 2 筆」＝最晚 7、未使用上限 2。',
    before: ':scope > .help-box + *',
    fields: [
      { key: 'booking_min_days_ahead', label: '最早可預約：今天起第幾天', type: 'number', default: '0', min: 0, max: 365, hint: '0＝今天就能訂；1＝最早隔天' },
      { key: 'booking_max_days_ahead', label: '最晚可預約：今天起幾天內', type: 'number', default: '0', min: 0, max: 365, hint: '0＝不限；超過的日期在前台日曆會變灰' },
      { key: 'booking_limit_active', label: '每位會員同時最多保留幾筆未使用的預約', type: 'number', default: '0', min: 0, max: 100, hint: '最能防止一個人把整個月訂完；用完或取消後才能再訂' },
      { key: 'booking_limit_per_month', label: '每位會員每月最多預約幾次', type: 'number', default: '0', min: 0, max: 1000, hint: '依預約日期所在月份計算' },
      { key: 'booking_limit_per_day', label: '每位會員同一天最多預約幾次', type: 'number', default: '0', min: 0, max: 100 },
    ],
  });
  settingsCard({
    page: 'content', title: 'LINE 官方帳號',
    intro: '控制網站上是否引導客人加入 LINE 官方帳號。',
    before: ':scope > .help-box + *',
    fields: [
      { key: 'show_line_promo', label: '預約成功後顯示「在 LINE 收到通知（加入 LINE 官方帳號）」提示', type: 'switch', default: '1', full: true,
        hint: '關閉後，客人預約完成的畫面不會再出現加入 LINE 的綠色提示框。' },
    ],
  });
  settingsCard({
    page: 'content', title: '預約未到自動停用',
    intro: '在「預約管理」按「未到」標記沒來的客人。同一位會員<b>當月</b>（依預約日期）未到次數達到設定值時，自動停用預約權限，並以 Email／LINE 通知客人。<br>停用到期自動恢復；也可隨時在「會員管理」手動解除。',
    before: ':scope > .help-box + *',
    fields: [
      { key: 'noshow_auto_suspend', label: '開啟未到自動停用', type: 'switch', default: '1', full: true },
      { key: 'noshow_limit_per_month', label: '當月第幾次未到就停用', type: 'number', default: '2', min: 1, max: 31 },
      { key: 'noshow_suspend_days', label: '停用天數', type: 'number', default: '60', min: 0, max: 3650, hint: '60＝約 2 個月；0＝永久停用（需手動解除）' },
    ],
  });
  settingsCard({
    page: 'content', title: 'AI 客服',
    intro: 'AI 會參考「Q&A 問答設定」的內容自動回答客人（網站客服與 LINE 共用）。<b>請勿在 Q&A 中放入不想公開的個人資料</b>（私人信箱、手機等），AI 可能會轉告客人。',
    before: ':scope > .help-box + *',
    fields: [
      { key: 'ai_auto_reply', label: '開啟 AI 自動回覆（網站＋LINE）', type: 'switch', default: '1', full: true,
        hint: '關閉後只回覆 Q&A 關鍵字設定的固定內容；其他訊息回覆「已收到您的訊息，客服人員將盡快回覆您」，由真人在「聊天記錄」或 LINE 官方帳號後台回覆。網站客服視窗的顯示與否在下方「前台功能顯示設定」。' },
    ],
  });
  settingsCard({
    page: 'content', title: 'SEO 與隱私權政策',
    intro: '設定搜尋引擎與分享到 LINE／Facebook 時顯示的說明與圖片，以及網站的隱私權政策內容（<a href="/privacy" target="_blank">查看頁面</a>）。',
    fields: [
      { key: 'search_indexing', label: '允許搜尋引擎收錄（Google 等）', type: 'switch', default: '0', full: true,
        hint: '關閉後，網站每一頁都會標示「不要收錄」，Google 下次讀取時會從搜尋結果移除（通常數天至數週）。想更快移除，可填下方 Google 驗證檔名後，到 Google Search Console 的「移除」工具申請。' },
      { key: 'google_verification_file', label: 'Google Search Console 驗證檔名', full: true, placeholder: '例：google1234abcd5678.html',
        hint: '在 Search Console 新增資源 → 選「HTML 檔案」驗證 → 只要把下載檔案的「檔名」貼在這裡並儲存，再回 Search Console 按「驗證」。' },
      { key: 'seo_description', label: '網站說明（搜尋結果／分享卡片，約 50–150 字）', type: 'textarea', rows: 3, full: true, placeholder: '留空則使用 Hero 說明文字' },
      { key: 'seo_image', label: '分享圖片網址', full: true, placeholder: '留空則使用第一間空間的封面照片' },
      { key: 'contact_address', label: '地址（顯示於搜尋結果）', full: true },
      { key: 'privacy_policy', label: '隱私權政策內容', type: 'textarea', rows: 12, full: true,
        load: async () => { try { return (await (await fetch('/api/privacy')).json()).text; } catch { return ''; } },
        hint: '可用 {site} 代入網站名稱、{contact} 代入聯絡方式' },
    ],
  });
}

// ══════════════════════════════════════════════
// 8. 後台操作紀錄
// ══════════════════════════════════════════════
function setupAuditCard() {
  const host = document.getElementById('page-logs');
  if (!host || host.querySelector('[data-audit]')) return;
  host.insertAdjacentHTML('beforeend', `<div class="card" data-audit style="margin-top:20px;">
    <div class="card-head"><div class="card-title">後台操作紀錄</div><button class="btn btn-outline btn-sm" onclick="loadAuditLogs()">重新載入</button></div>
    <div class="card-body">
      <div class="lt-bar">
        <input type="search" id="au-q" placeholder="搜尋動作或內容…" oninput="clearTimeout(window._auT);window._auT=setTimeout(loadAuditLogs,300)">
        <input type="search" id="au-user" placeholder="帳號" style="min-width:110px;" oninput="clearTimeout(window._auT);window._auT=setTimeout(loadAuditLogs,300)">
        <select id="au-method" onchange="loadAuditLogs()"><option value="">全部動作</option><option value="POST">新增／執行</option><option value="PUT">修改</option><option value="PATCH">修改（部分）</option><option value="DELETE">刪除</option></select>
        <input type="date" id="au-from" onchange="loadAuditLogs()"><input type="date" id="au-to" onchange="loadAuditLogs()">
      </div>
      <div id="au-list" style="font-size:13px;">載入中…</div>
    </div></div>`);
  loadAuditLogs();
}
async function loadAuditLogs() {
  const q = new URLSearchParams();
  [['q', 'au-q'], ['user', 'au-user'], ['method', 'au-method'], ['from', 'au-from'], ['to', 'au-to']].forEach(([k, id]) => { const v = document.getElementById(id)?.value; if (v) q.set(k, v); });
  const el = document.getElementById('au-list'); if (!el) return;
  try {
    const d = await (await fetch('/admin/api/audit-logs?' + q)).json();
    el.innerHTML = d.logs && d.logs.length ? `<div style="color:var(--ink-60);margin-bottom:8px;">共 ${d.total} 筆</div><div class="tbl-wrap"><table>
      <thead><tr><th>時間</th><th>帳號</th><th>動作</th><th>內容</th><th>結果</th><th>IP</th></tr></thead><tbody>` +
      d.logs.map(l => `<tr><td style="white-space:nowrap;">${l.created_at}</td><td>${xmEsc(l.username)}</td><td style="white-space:nowrap;">${xmEsc(l.action)}</td>
        <td style="font-size:12px;color:var(--ink-60);max-width:420px;word-break:break-all;">${xmEsc(l.path)}<br>${xmEsc(l.detail)}</td>
        <td>${l.status < 400 ? '<span style="color:var(--green);">成功</span>' : `<span style="color:var(--red);">失敗 ${l.status}</span>`}</td>
        <td style="font-family:monospace;font-size:12px;">${xmEsc(l.ip_address)}</td></tr>`).join('') + '</tbody></table></div>'
      : '<div style="color:var(--ink-60);padding:20px;text-align:center;">沒有符合的紀錄</div>';
  } catch { el.textContent = '載入失敗'; }
}

// ══════════════════════════════════════════════
// 9. 寄信紀錄
// ══════════════════════════════════════════════
function setupEmailLogCard() {
  const host = document.getElementById('page-logs');
  if (!host || host.querySelector('[data-maillog]')) return;
  host.insertAdjacentHTML('beforeend', `<div class="card" data-maillog style="margin-top:20px;">
    <div class="card-head"><div class="card-title">寄信紀錄</div><button class="btn btn-outline btn-sm" onclick="loadEmailLogs()">重新載入</button></div>
    <div class="card-body">
      <div style="font-size:12px;color:var(--ink-60);margin-bottom:10px;">系統寄出的每一封信（註冊驗證、預約確認、提醒、重設密碼等）都會記錄在這裡。</div>
      <div class="lt-bar">
        <input type="search" id="ml-q" placeholder="搜尋收件人或主旨…" oninput="clearTimeout(window._mlT);window._mlT=setTimeout(loadEmailLogs,300)">
        <select id="ml-result" onchange="loadEmailLogs()"><option value="">全部結果</option><option value="1">寄出成功</option><option value="0">寄送失敗</option></select>
        <select id="ml-cat" onchange="loadEmailLogs()"><option value="">全部類型</option><option>帳號驗證</option><option>預約確認</option><option>預約通知</option><option>預約提醒</option><option>預約取消</option><option>重設密碼</option><option>帳號停用</option><option>其他</option></select>
        <input type="date" id="ml-from" onchange="loadEmailLogs()"><input type="date" id="ml-to" onchange="loadEmailLogs()">
      </div>
      <div id="ml-list" style="font-size:13px;">載入中…</div>
    </div></div>`);
  loadEmailLogs();
}
async function loadEmailLogs() {
  const q = new URLSearchParams();
  [['q', 'ml-q'], ['result', 'ml-result'], ['category', 'ml-cat'], ['from', 'ml-from'], ['to', 'ml-to']].forEach(([k, id]) => { const v = document.getElementById(id)?.value; if (v) q.set(k, v); });
  const el = document.getElementById('ml-list'); if (!el) return;
  try {
    const d = await (await fetch('/admin/api/email-logs?' + q)).json();
    el.innerHTML = d.logs && d.logs.length ? `<div style="color:var(--ink-60);margin-bottom:8px;">共 ${d.total} 封</div><div class="tbl-wrap"><table>
      <thead><tr><th>時間</th><th>收件人</th><th>類型</th><th>主旨</th><th>結果</th><th>觸發來源</th></tr></thead><tbody>` +
      d.logs.map(l => `<tr><td style="white-space:nowrap;">${l.created_at}</td><td>${xmEsc(l.to_addr)}</td><td style="white-space:nowrap;">${xmEsc(l.category)}</td>
        <td style="max-width:320px;">${xmEsc(l.subject)}</td>
        <td>${l.success ? '<span style="color:var(--green);">寄出</span>' : `<span style="color:var(--red);" title="${xmEsc(l.error)}">失敗</span>`}</td>
        <td style="font-size:12px;color:var(--ink-60);">${xmEsc(l.source)}${l.ip_address ? '<br>' + xmEsc(l.ip_address) : ''}</td></tr>`).join('') + '</tbody></table></div>'
      : '<div style="color:var(--ink-60);padding:20px;text-align:center;">沒有符合的寄信紀錄</div>';
  } catch { el.textContent = '載入失敗'; }
}

// ══════════════════════════════════════════════
// 10. 即時同步：每 5 秒比對資料版本，目前頁面的資料有變動才重新載入
// ══════════════════════════════════════════════
const SYNC_PAGES = {
  dashboard:   { on: ['bookings', 'rooms', 'blocked'], run: () => { loadStats(); loadFloorStatus(true); loadDashboardBookings(); } },
  bookings:    { on: ['bookings', 'rooms'], run: () => loadBookings() },
  rooms:       { on: ['rooms'], run: () => loadRoomsAdmin() },
  photos:      { on: ['rooms'], run: () => loadPhotos() },
  blocked:     { on: ['blocked'], run: () => loadBlockedSlots() },
  lineusers:   { on: ['lineusers'], run: () => loadLineUsers() },
  members:     { on: ['members', 'bookings', 'points'], run: () => { loadMembers(); loadMemberStats(); } },
  redemption:  { on: ['redemption'], run: () => { loadAdminRedemptionItems(); loadAdminRedemptionRecords(); } },
  coupons:     { on: ['coupons'], run: () => loadCoupons() },
  points:      { on: ['points', 'members'], run: () => loadPointsPage() },
  consumption: { on: ['bookings'], run: () => loadConsumptionPage() },
  scan:        { on: ['points'], run: () => loadScanHistory() },
  chat:        { on: ['chat'], run: () => loadChatSessions() },
  lineqa:      { on: ['lineqa'], run: () => loadLineQA() },
  accounts:    { on: ['accounts'], run: () => loadAccounts() },
  logs:        { on: ['logs'], run: () => { loadLoginLogs(); loadAuditLogs(); loadEmailLogs(); } },
};
// 設定頁是大張表單，不自動覆蓋輸入中的內容，只提示有人改過
const SYNC_FORMS = ['content', 'formfields', 'payment', 'tier', 'linecontent'];
let _syncSeen = null, _syncPage = '', _syncBusy = false, _syncOwnSave = false;

function syncPaused() {   // 視窗開著、正在拖曳照片時先不更新，關閉後的下一次比對會補上
  return !!document.querySelector('.modal.show, .xm-overlay') ||
    ['couponModal', 'cropModal'].some(id => { const e = document.getElementById(id); return e && e.style.display && e.style.display !== 'none'; });
}
function syncNotice(show) {
  let el = document.getElementById('sync-notice');
  if (!show) { if (el) el.remove(); return; }
  if (el) return;
  el = document.createElement('div'); el.id = 'sync-notice';
  el.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:2500;background:#fff8e1;border:1px solid #f0c040;color:#7a5c00;border-radius:10px;padding:10px 16px;font-size:13px;box-shadow:0 6px 20px rgba(0,0,0,.15);display:flex;gap:12px;align-items:center;';
  el.innerHTML = '<span>設定剛在其他地方更新過。請先重新載入再修改，以免蓋掉對方的內容。</span><button class="btn btn-outline btn-sm">重新載入</button>';
  el.querySelector('button').onclick = () => { _dirty = false; location.reload(); };
  document.body.appendChild(el);
}
async function syncTick() {
  if (document.hidden || _syncBusy) return;
  const page = (document.querySelector('.page.active')?.id || '').replace('page-', '');
  _syncBusy = true;
  try {
    const r = await fetch('/admin/api/sync', { headers: H });
    if (r.status === 401) { location.href = '/admin'; return; }
    if (!r.ok) return;
    const now = await r.json(), seen = _syncSeen;
    if (page !== _syncPage || !seen) { _syncPage = page; _syncSeen = now; syncNotice(false); return; }   // 剛切換頁面：資料是新的
    if (SYNC_FORMS.includes(page)) {
      if (now.settings !== seen.settings && !_syncOwnSave) syncNotice(true);
      _syncOwnSave = false; _syncSeen = now; return;
    }
    const cfg = SYNC_PAGES[page];
    if (cfg && cfg.on.some(k => now[k] !== seen[k])) {
      if (syncPaused()) return;   // 保留舊版本，下次再比對
      cfg.run();
    }
    _syncSeen = now;
  } catch {} finally { _syncBusy = false; }
}
function setupSync() {
  const _f = window.fetch;
  window.fetch = function (url, opt) {   // 自己儲存設定造成的變動不用提示
    const p = _f(url, opt);
    if (opt && opt.method && opt.method !== 'GET' && /site-content|tier-settings|site-logo/.test(String(url))) p.then(r => { if (r.ok) _syncOwnSave = true; }, () => {});
    return p;
  };
  syncTick(); setInterval(syncTick, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) syncTick(); });
}

function adminExtrasInit() {
  injectHelp();
  setupListTools();
  addToolbarButtons();
  detectSuperadmin();
  setupSettingsCards();
  setupAuditCard();
  setupEmailLogCard();
  setupSync();
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', adminExtrasInit);
else adminExtrasInit();
