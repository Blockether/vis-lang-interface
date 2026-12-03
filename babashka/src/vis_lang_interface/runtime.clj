(ns vis-lang-interface.runtime
  "Send line-delimited JSON to a language runtime in the session jail."
  (:require [babashka.fs :as fs]
            [cheshire.core :as json]
            [clojure.string :as str]
            [vis-lang-interface.host :as host]
            [vis-lang-interface.process :as process]
            [vis-lang-interface.project :as project])
  (:import [java.io BufferedInputStream ByteArrayOutputStream FileInputStream RandomAccessFile]
           [java.util UUID]
           [java.util.concurrent LinkedBlockingQueue TimeUnit]))

(def default-timeout-s 120)
(def idle-limit-s 900)
(def idle-env "VIS_LANG_IDLE_S")

(defn- snapshot [{:keys [id]}] (process/shell-wait id 0))

(defn running?
  "Return true when the host still has a live runtime."
  [{:keys [closed?] :as runtime}]
  (and (not @closed?) (boolean (process/shell-running? (snapshot runtime)))))

(defn log-tail
  "Return the last nonblank lines of the runtime's shell log."
  ([runtime] (log-tail runtime 40))
  ([runtime lines]
   (vec (take-last lines (remove str/blank? (str/split-lines
                                             (or (process/shell-field (snapshot runtime) :out) "")))))))

(defn- pump! [^BufferedInputStream input ^LinkedBlockingQueue pending closed?]
  (future
    (try
      (let [frame (ByteArrayOutputStream.)]
        (loop []
          (when-not @closed?
            (let [byte (.read input)]
              (cond
                (neg? byte) nil
                (= 10 byte) (do (.put pending (.toString frame "UTF-8")) (.reset frame) (recur))
                (>= (.size frame) 16777216)
                (throw (ex-info "The runtime response is larger than 16 MiB." {}))
                :else (do (.write frame byte) (recur)))))))
      (catch Exception e
        (when-not @closed? (.offer pending e)))
      (finally (.offer pending ::eof)))))

(defn stop
  "Stop the jailed shell and remove its private rendezvous."
  [{:keys [id directory closed? lock ^RandomAccessFile holder ^BufferedInputStream input pump]}]
  (locking lock
    (when (compare-and-set! closed? false true)
      (try (process/shell-cancel! id)
           (finally
             (try (.close holder)
                  (finally
                    (future-cancel pump)
                    (try (.close input)
                         (finally (fs/delete-tree directory))))))))))

(defn start
  "Start a jailed runtime. Keep its handle between calls in the same worker."
  ([argv] (start argv {}))
  ([argv {:keys [idle-s env read-only read-write shell-id] :or {idle-s idle-limit-s} :as opts}]
   (when (and shell-id ((host/api 'shell-attach) (str shell-id)))
     (throw (ex-info "A runtime uses this shell ID. Keep its original handle or stop it first." {})))
   (doseq [op '[shell! shell-wait shell-cancel!]] (host/api op))
   (let [command (process/shell-command argv)
         cwd (str (project/absolute-path (or (:cwd opts) (:dir opts) (host/workspace-root))))
         dir (fs/create-temp-dir {:dir (str ((host/api 'state-dir))) :prefix "vis-lang-runtime-"})
         requests (fs/path dir "requests"), answers (fs/path dir "answers")
         input-holder (volatile! nil), answer-stream (volatile! nil), started (volatile! nil)
         launch {:cwd cwd, :read-only read-only, :read-write (conj (vec read-write) dir)}
         q process/shell-word]
     (try
       (let [setup (process/settled-shell!
                    (process/shell-command ["mkfifo" "-m" "600" requests answers]) launch 10)]
         (when-not (= 0 (process/shell-field setup :exit))
           (throw (ex-info "Cannot make the Vis language runtime FIFOs." {}))))
       ;; Open answers read-write before launch. The child owns the other ends.
       (vreset! input-holder (RandomAccessFile. (str answers) "rw"))
       (vreset! answer-stream (BufferedInputStream. (FileInputStream. (str answers))))
       (let [line (str "exec " command " 3<>" (q requests) " <" (q requests) " >" (q answers))
             runtime-id (or shell-id (str "vis-lang-" (UUID/randomUUID)))
             shell (process/shell! line (assoc launch :shell-id runtime-id :timeout-secs 0
                                                :env (assoc env idle-env (str (max 0 idle-s))
                                                                "VIS_LANG_RENDEZVOUS" (str dir))))
             id (process/shell-field shell :id)]
         (vreset! started id)
         (when-not (process/shell-running? shell)
           (throw (ex-info (str (first argv) " did not start. " (process/shell-field shell :out))
                           {:type :runtime-gone})))
         (let [pending (LinkedBlockingQueue. 256)
               closed? (atom false)
               pump (pump! @answer-stream pending closed?)]
           {:id id, :command (mapv str argv), :cwd cwd
            :directory dir, :requests requests, :holder @input-holder, :input @answer-stream
            :pending pending, :closed? closed?, :lock (Object.), :pump pump}))
       (catch Throwable e
         (when @started (try (process/shell-cancel! @started) (catch Exception _)))
         (when-let [^BufferedInputStream stream @answer-stream] (.close stream))
         (when-let [^RandomAccessFile holder @input-holder] (.close holder))
         (fs/delete-tree dir)
         (throw e))))))

(defn- stopped [{:keys [command cwd]}]
  (ex-info (str "The " (first command) " runtime for " cwd " stopped before it answered.")
           {:type :runtime-gone}))

(defn- object-line [line]
  (try (let [value (json/parse-string line)] (when (map? value) value))
       (catch Exception _ nil)))

(defn- remaining [deadline] (max 0.0 (/ (- deadline (System/nanoTime)) 1.0e9)))

(defn- write-request! [{:keys [directory requests cwd]} payload deadline]
  (let [spool (process/run-directory "request")
        file (fs/path spool "request.json")
        command (str (process/shell-command ["cat" file]) " >" (process/shell-word requests))]
    (try
      (spit (str file) (str (json/generate-string payload) "\n") :encoding "UTF-8")
      (process/settled-shell! command {:cwd cwd, :read-write [spool directory]} (remaining deadline))
      (finally (fs/delete-tree spool)))))

(defn- await-answer [{:keys [^LinkedBlockingQueue pending] :as runtime} deadline wants]
  (loop []
    (when-let [seconds (let [left (remaining deadline)] (when (pos? left) left))]
      (let [line (.poll pending (long (Math/ceil (* 1000 (min 0.5 seconds)))) TimeUnit/MILLISECONDS)
            answer (when (string? line) (object-line line))]
        (cond
          (instance? Throwable line) (throw line)
          (= ::eof line) (throw (stopped runtime))
          (and answer (or (nil? wants) (= (str wants) (str (get answer "id"))))) answer
          (and (nil? line) (not (running? runtime))) (throw (stopped runtime))
          :else (recur))))))

(defn request
  "Send one JSON request and return its reply with string keys.

  Serialize exchanges. If :wants is present, accept only the answer with its ID.
  Stop the runtime on timeout so its late answer cannot reach another call."
  ([runtime payload] (request runtime payload default-timeout-s {}))
  ([runtime payload timeout-s] (request runtime payload timeout-s {}))
  ([{:keys [lock command] :as runtime} payload timeout-s {:keys [wants]}]
   (locking lock
     (when-not (running? runtime) (throw (stopped runtime)))
     (try
       (let [deadline (+ (System/nanoTime) (* 1.0e9 timeout-s))
             write (write-request! runtime payload deadline)]
         (or (when (= 0 (process/shell-field write :exit)) (await-answer runtime deadline wants))
             (when (and (not (process/shell-field write :timed-out))
                        (not= 0 (process/shell-field write :exit)))
               (throw (ex-info "Cannot send a request to the runtime." {:type :runtime-gone})))
             (throw (ex-info (str (first command) " did not answer within " timeout-s "s.")
                             {:type :runtime-timeout}))))
       (catch Throwable e
         (try (stop runtime) (catch Exception _))
         (throw e))))))
