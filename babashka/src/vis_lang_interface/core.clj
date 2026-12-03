(ns vis-lang-interface.core
  "Shared helpers and results. The extension adds no tools."
  (:require [vis-lang-interface.changes :as changes]
            [vis-lang-interface.project :as project]))

(def line-changes changes/line-changes)
(def project-root project/project-root)
(def string-list project/string-list)
(def source-files project/source-files)
(def aliased project/aliased)
