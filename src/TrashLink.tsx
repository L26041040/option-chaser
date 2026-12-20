/**
 * 劇本庫頁標題列的「垃圾桶」入口（UX-01／#474）。
 *
 * 垃圾桶移出導覽列（手機底部、電腦頂部）後，入口放在劇本庫頁的標題列（手機與電腦各一處，
 * 同一個元件）：連到既有 `#/trash`，**寫出文字**（不能只放圖示——標題列旁邊另有一顆
 * 「選取要移入垃圾桶的劇本」圖示鈕，功能不同，不可混淆），點擊範圍 ≥ 44×44 CSS px。
 * 垃圾桶頁本身、路由、還原／刪除行為都不變。
 */
import { TrashIcon } from "./icons";
import { trashHash } from "./route";

export default function TrashLink() {
  return (
    <a className="trash-link" href={trashHash()}>
      <TrashIcon />
      垃圾桶
    </a>
  );
}
