# タブ・ホーム画面のアイコンを作る。python3 scripts/icons.py
# 角丸の色地+白い記号(scripts/site_icon.py)。サイトごとに記号と色だけ変える。ポータル(my-portal)とは別デザイン
import sys
sys.path.insert(0, 'scripts')
from site_icon import write_all
write_all('public/icons', 'tag', (214, 64, 20), (245, 150, 20))
