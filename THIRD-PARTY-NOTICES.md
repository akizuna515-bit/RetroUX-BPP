# 第三者のソフトウェア

## この ZIP に含むもの

`runtime\python\` には、RetroUX-BPP を動かすための第三者のソフトウェアを同梱しています。**これらは RetroUX-BPP の一部ではなく、`LICENSE.txt` の利用許諾は及びません。** それぞれのライセンスに従います。本文は `licenses\` にあります。

| もの | ライセンス | 本文 | 入手元 |
| --- | --- | --- | --- |
| Python 3.12.10（Windows の埋め込み版。64 ビット） | PSF License | `licenses\Python-LICENSE.txt` | https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip |
| PySide6_Essentials・shiboken6 6.11.2（Qt 6.11.2 を含む） | LGPL-3.0-only で再配布（配布元の表示は LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only） | `licenses\LGPL-3.0.txt`・`licenses\GPL-3.0.txt` | https://pypi.org/project/PySide6-Essentials/6.11.2/ ・ https://pypi.org/project/shiboken6/6.11.2/ |
| Qt に含まれる第三者の部品（PCRE2・zlib・FreeType・libpng・HarfBuzz など） | 部品ごとのライセンス | `licenses\Qt-third-party.txt` | Qt のソースに含まれる |
| Python に含まれる第三者の部品（OpenSSL・SQLite・zlib・bzip2・xz・libffi・expat・mpdecimal など） | 部品ごとのライセンス | `licenses\Python-LICENSE.txt`・Python のソース | https://www.python.org/ |
| Microsoft Visual C++ ランタイム（`vcruntime140*.dll`・`msvcp140*.dll`） | Microsoft の再配布の条件。これらのファイルに含まれる Microsoft の表示を変えず、利用者がこれらを単体で再配布しないこと | — | Python・PySide6 の配布物に含まれる |

**PySide6・Qt について**

- ソースコード：PySide6 と shiboken6 は https://code.qt.io/cgit/pyside/pyside-setup.git/ のタグ v6.11.2、Qt は https://code.qt.io/cgit/qt/qtbase.git/ のタグ v6.11.2 から入手できます。
- 改変：ソースもバイナリも改変していません。配布物を小さくするため、使わないファイル（QtCore・QtGui・QtWidgets 以外のモジュール、QML、開発用の道具、翻訳、一部のプラグインなど）を外しています。
- 置き換え：`runtime\python\Lib\site-packages\` の `PySide6` と `shiboken6` は、互換のある別の版に置き換えられます。`LICENSE.txt` はこの権利を制限しません。
- `licenses\Qt-third-party.txt` は、Qt 6.11.2（qtbase v6.11.2）の `qt_attribution.json` から、Windows の QtCore・QtGui・QtWidgets に入る部品を取り出したものです（RetroUX_Wiz 0.3.0 と同じ表示）。

**Python について**

- 埋め込み版を変えずに使い、検索先の設定（`python312._pth`）だけを RetroUX-BPP 用に書いています。PySide6 のほかに追加のライブラリはありません。

## この ZIP に含まないもの

利用者が自分で用意し、初回設定で指定します。

| もの | ライセンス |
| --- | --- |
| ファミコン版「ベストプレープロ野球スペシャル」の ROM | 原作の権利者の著作物 |
| FCEUX 2.6.6 | GPL-2.0-or-later |

FCEUX の初回設定では、公式の ZIP（`fceux-2.6.6-win64.zip`）の中身の SHA-256 の一覧（`scripts\bpb_ui\fceux_266_win64.json`）と照らして、利用者が指定した FCEUX のファイルを写します。この一覧は、ファイルの名前と SHA-256 だけで、FCEUX のファイルそのものは含みません。

## 原作の内容

RetroUX-BPP は、原作の絵・音・プログラムを含みません。ゲームの情報は、利用者の ROM と、FCEUX のセーブから実行時に読みます。
