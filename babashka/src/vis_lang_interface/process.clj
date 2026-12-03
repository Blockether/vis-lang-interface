(ns vis-lang-interface.process
  "Run language tools inside the session jail."
  (:require [babashka.fs :as fs]
            [clojure.string :as str]
            [vis-lang-interface.host :as host]
            [vis-lang-interface.project :as project])
  (:import [java.io FileInputStream]))

(defn ^:no-doc shell-word [value]
  (str "'" (str/replace (str value) "'" "'\"'\"'") "'"))

(defn ^:no-doc shell-command [argv]
  (when-not (and (sequential? argv) (seq argv) (not (str/blank? (str (first argv)))))
    (throw (ex-info "Give a command argument vector." {})))
  (str/join " " (map shell-word argv)))

(defn ^:no-doc shell! [line {:keys [cwd dir env read-only read-write shell-id timeout-secs]}]
  ((host/api 'shell!) line
   (cond-> {:cwd (str (project/absolute-path (or dir cwd (host/workspace-root))))}
     env (assoc :env env)
     (seq read-only) (assoc :read-only (mapv (comp str project/absolute-path) read-only))
     (seq read-write) (assoc :read-write (mapv (comp str project/absolute-path) read-write))
     shell-id (assoc :shell-id (str shell-id))
     (some? timeout-secs) (assoc :timeout-secs timeout-secs))))

(defn ^:no-doc shell-field [row k]
  (get row k (get row (str/replace (name k) "-" "_"))))

(defn ^:no-doc shell-running? [row]
  (and (shell-field row :id)
       (#{:running "running"} (shell-field row :status))))

(defn ^:no-doc shell-wait [id seconds] ((host/api 'shell-wait) id seconds))
(defn ^:no-doc shell-cancel! [id] ((host/api 'shell-cancel!) id))

(defn ^:no-doc settled-shell!
  "Run a shell line with a deadline. Report timeouts without leaving a child."
  [line opts seconds]
  (doseq [op '[shell! shell-wait shell-cancel!]] (host/api op))
  (let [deadline (+ (System/nanoTime) (* seconds 1.0e9))
        start (shell! line (assoc opts :timeout-secs 0))
        id (shell-field start :id)]
    (if-not (shell-running? start)
      start
      (try
        (let [remaining (max 0.0 (/ (- deadline (System/nanoTime)) 1.0e9))
              result (shell-wait id remaining)]
          (if (shell-running? result)
            (do (shell-cancel! id) (assoc result :timed-out true))
            result))
        (catch Throwable e
          (try (shell-cancel! id) (catch Exception _))
          (throw e))))))

(defn temp-dir
  "Return the absolute path to the calling session's jail-granted scratch directory."
  []
  (let [path (fs/path ((host/api 'temp-dir)))]
    (when-not (fs/absolute? path)
      (throw (ex-info "Vis did not return an absolute scratch directory." {})))
    path))

(defn run-directory
  "Make a private directory for one run. Its caller removes it."
  [name]
  (fs/create-temp-dir {:dir (str (temp-dir)) :prefix (str "vis-lang-" name "-")}))

(defn run
  "Run argv in the jail and capture stdout and stderr separately."
  ([argv] (run argv {}))
  ([argv {:keys [timeout-s timeout-secs stdin read-write] :as opts}]
   (let [command (shell-command argv)
         budget (or timeout-secs timeout-s 300)
         _ (host/api 'shell!)
         dir (run-directory "run")
         out (fs/path dir "out"), err (fs/path dir "err"), in (fs/path dir "in")
         started (System/nanoTime)]
     (try
       (when (some? stdin) (spit (str in) (str stdin) :encoding "UTF-8"))
       (fs/create-file out)
       (fs/create-file err)
       ;; Read the original files, even if a child replaces their names.
       (with-open [stdout (FileInputStream. (str out))
                   stderr (FileInputStream. (str err))]
         (let [line (str command " >" (shell-word out) " 2>" (shell-word err)
                       (when (some? stdin) (str " <" (shell-word in))))
             settled (settled-shell! line (assoc opts :read-write (conj (vec read-write) dir)) budget)
             exit (shell-field settled :exit)
             out (slurp stdout :encoding "UTF-8")
             err (slurp stderr :encoding "UTF-8")]
         (cond
           (or (shell-field settled :timed-out) (shell-field settled :is-timed-out))
           (throw (ex-info (str (first argv) " did not finish within " budget "s.")
                           {:type :tool-timeout}))
           (not (integer? exit))
           (throw (ex-info (str (first argv) " ended without an exit status.") {}))
           (and (= 127 exit) (str/includes? err "not found"))
           (throw (ex-info (str (first argv) " is not on PATH") {:type :tool-missing}))
           :else {:command (mapv str argv), :exit-code exit, :is-ok (zero? exit)
                  :out out, :err err
                  :duration-ms (or (shell-field settled :duration-ms)
                                   (quot (- (System/nanoTime) started) 1000000))})))
       (finally (fs/delete-tree dir))))))

(defn spawn
  "Start argv inside the jail. Return the SDK shell snapshot."
  ([argv] (spawn argv {}))
  ([argv opts] (shell! (str "exec " (shell-command argv)) (assoc opts :timeout-secs 0))))

(defn tool-path
  "Find an executable on the jailed child's PATH, or report its install hint."
  ([program] (tool-path program ""))
  ([program hint] (tool-path program hint {}))
  ([program hint opts]
   (let [program (str program)
         {:keys [is-ok out]}
         (run ["/bin/sh" "-c" "command -v -- \"$1\"" "vis-lang" program] opts)
         path (str/trim-newline out)
         dir (project/absolute-path (or (:dir opts) (:cwd opts) (host/workspace-root)))]
     (if (and is-ok (not (str/blank? path)) (str/includes? path "/"))
       (str (fs/normalize (if (fs/absolute? path) (fs/path path) (fs/path dir path))))
       (throw (ex-info (str program " is not on PATH" (when (seq hint) (str ". " hint)))
                       {:type :tool-missing}))))))
