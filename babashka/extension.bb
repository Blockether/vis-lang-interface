;; Generate vis-extension.json with Vis implementation/print-manifest!.
(ns vis-lang-interface.extension)

{:vis/extension
 {:name "vis-lang-interface"
  :version "5.2.0"
  :description "The shared contract for Vis language extensions."
  :category :tools
  :prompts {:python "" :babashka ""}
  :implementations {:python {:entry "extension.py"}}
  :tools []}}
