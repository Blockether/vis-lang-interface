(ns ^:no-doc vis-lang-interface.host
  (:require [vis.extension]))

(defn api
  "Resolve an SDK operation or report the minimum capability that Vis must supply."
  [op]
  (or (ns-resolve 'vis.extension op)
      (throw (ex-info (str "This Vis does not support vis.extension/" op ". Update Vis.") {}))))

(defn workspace-root [] ((api 'workspace-root)))
