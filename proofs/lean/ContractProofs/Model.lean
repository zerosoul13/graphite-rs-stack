/-!
# Formal model of the Brownfield drop-in compatibility contract (v0.4.0)

This module models the observable semantics in `docs/contract/drop-in.md` that
are covered by the starter golden-signal suite. The model is intentionally
abstract: it captures the normative decisions (accept/reject, last-write-wins,
canonical tag ordering, window membership, retention, and future clipping)
without modeling Rust implementation details.

The executable suite remains the oracle cross-check for this model. Proving
that the Rust ports refine the model is separate work and is not claimed here.
-/

namespace Contract

/-! ## Ingest and stored state (`DROP-ING-01`, `DROP-ING-02`, `DROP-TIME-01`) -/

abbrev Timestamp := Int
abbrev Value := Rat
abbrev Metric := String

/-- Lexical classification of a plaintext value field. `nan` matches the
oracle's rejection of `math.IsNaN`; numeric infinities are accepted by the
oracle (`strconv.ParseFloat` returns no error and `inf` is not NaN) and are not
enumerated in this abstract model. -/
inductive RawValue where
  | finite (value : Value)
  | nan
  | nonNumeric
  deriving Repr, DecidableEq

def parseRawValue : RawValue → Option Value
  | .finite value => some value
  | .nan => none
  | .nonNumeric => none

/-- Lexical classification of a plaintext timestamp field. A numeric fractional
timestamp carries its truncated int64 seconds, matching go-carbon v0.19.1
(`strconv.ParseFloat` then `int64(tsf)`). `nan` matches the oracle's rejection
of `math.IsNaN`; a numeric infinite timestamp is accepted by the parser and
truncates out-of-range to int64 min on amd64, so it is not enumerated here. -/
inductive RawTimestamp where
  | integer (ts : Timestamp)
  | fractional (ts : Timestamp)
  | nan
  | nonNumeric
  deriving Repr, DecidableEq

def parseRawTimestamp : RawTimestamp → Option Timestamp
  | .integer ts => some ts
  | .fractional ts => some ts
  | .nan => none
  | .nonNumeric => none

/-- A classified plaintext record. -/
inductive Record where
  | valid (metric : Metric) (ts : Timestamp) (value : Value)
  | malformed
  deriving Repr

/-- `DROP-ING-01`: valid records are accepted with their submitted timestamp and value. -/
def acceptRecord : Record → Option (Metric × Timestamp × Value)
  | .valid metric ts value => some (metric, ts, value)
  | .malformed => none

/-- `DROP-ING-02`: NaN and non-numeric values and NaN and non-numeric
timestamps reject the record; numeric fractional timestamps are truncated to
their int64 seconds and accepted. The oracle (`go-carbon` v0.19.1
`receiver/parse/plain.go`) rejects only `ParseFloat` errors and `math.IsNaN`;
numeric infinities are accepted and are not enumerated in this abstract model. -/
def classifyRecord (metric : Metric) (value : RawValue) (ts : RawTimestamp) : Record :=
  match parseRawValue value, parseRawTimestamp ts with
  | some v, some t => .valid metric t v
  | _, _ => .malformed

/-- Stored samples for one metric, newest accepted write first. -/
abbrev MetricStore := List (Timestamp × Value)

/-- Last-write-wins insertion: a later write shadows any earlier write at the same timestamp. -/
def insertSample (store : MetricStore) (ts : Timestamp) (value : Value) : MetricStore :=
  (ts, value) :: store.filter (fun entry => entry.1 != ts)

/-- Effective value at a timestamp: first matching entry wins because writes are prepended. -/
def lookupValue : MetricStore → Timestamp → Option Value
  | [], _ => none
  | (ts, value) :: rest, query =>
      if ts == query then some value else lookupValue rest query

/-- Number of stored writes for a timestamp. -/
def countAt : MetricStore → Timestamp → Nat
  | [], _ => 0
  | (ts, _) :: rest, query =>
      (if ts == query then 1 else 0) + countAt rest query

/-- In-memory ingest state: one sample store per metric. -/
abbrev IngestState := List (Metric × MetricStore)

def lookupMetric : IngestState → Metric → MetricStore
  | [], _ => []
  | (metric, store) :: rest, query =>
      if metric == query then store else lookupMetric rest query

def setMetric (state : IngestState) (metric : Metric) (store : MetricStore) : IngestState :=
  (metric, store) :: state.filter (fun entry => entry.1 != metric)

/-- Apply one classified record. Malformed records leave the state unchanged. -/
def applyRecord (state : IngestState) (record : Record) : IngestState :=
  match acceptRecord record with
  | none => state
  | some (metric, ts, value) =>
      setMetric state metric (insertSample (lookupMetric state metric) ts value)

/-- Insertion sort by timestamp, used to return out-of-order points in timestamp order. -/
def insertSortedByTime (entry : Timestamp × Value) : List (Timestamp × Value) → List (Timestamp × Value)
  | [] => [entry]
  | head :: tail =>
      if entry.1 ≤ head.1 then entry :: head :: tail
      else head :: insertSortedByTime entry tail

def effectiveSamples (store : MetricStore) : List (Timestamp × Value) :=
  store.foldr (fun entry acc => insertSortedByTime entry acc) []

def isSortedByTime : List (Timestamp × Value) → Bool
  | [] => true
  | [_] => true
  | a :: b :: rest => decide (a.1 ≤ b.1) && isSortedByTime (b :: rest)

/-! ### Ingest theorems -/

theorem parse_finite_some (value : Value) :
    parseRawValue (.finite value) = some value := rfl

theorem parse_nan_none : parseRawValue .nan = none := rfl

theorem parse_nonnumeric_none : parseRawValue .nonNumeric = none := rfl

theorem malformed_rejected : acceptRecord .malformed = none := rfl

theorem nan_value_rejected (metric : Metric) (ts : RawTimestamp) :
    classifyRecord metric .nan ts = .malformed := by
  unfold classifyRecord
  simp [parseRawValue, parseRawTimestamp]

theorem nonnumeric_value_rejected (metric : Metric) (ts : RawTimestamp) :
    classifyRecord metric .nonNumeric ts = .malformed := by
  unfold classifyRecord
  simp [parseRawValue]

theorem nan_timestamp_rejected (metric : Metric) (value : RawValue) :
    classifyRecord metric value .nan = .malformed := by
  unfold classifyRecord
  cases value <;> simp [parseRawValue, parseRawTimestamp]

theorem nonnumeric_timestamp_rejected (metric : Metric) (value : RawValue) :
    classifyRecord metric value .nonNumeric = .malformed := by
  unfold classifyRecord
  cases value <;> simp [parseRawValue, parseRawTimestamp]

/-- `DROP-ING-02`: a numeric fractional timestamp is accepted and truncated to
its int64 seconds, matching go-carbon v0.19.1. -/
theorem fractional_timestamp_truncated (metric : Metric) (value : Value) (ts : Timestamp) :
    classifyRecord metric (.finite value) (.fractional ts) = .valid metric ts value := by
  unfold classifyRecord
  simp [parseRawValue, parseRawTimestamp]

/-- `DROP-ING-02`: malformed input is isolated and cannot corrupt stored samples. -/
theorem malformed_record_isolated (state : IngestState) :
    applyRecord state .malformed = state := rfl

/-- `DROP-TIME-01`: the last accepted write for `(metric, timestamp)` wins. -/
theorem insert_last_write_wins (store : MetricStore) (ts : Timestamp) (value : Value) :
    lookupValue (insertSample store ts value) ts = some value := by
  simp [lookupValue, insertSample]

theorem lookupValue_filter_ne (store : MetricStore) (removed query : Timestamp)
    (h : removed ≠ query) :
    lookupValue (store.filter (fun entry => entry.1 != removed)) query =
      lookupValue store query := by
  induction store with
  | nil => rfl
  | cons head tail ih =>
      rcases head with ⟨stamp, value⟩
      by_cases hk : stamp = removed
      · have hdrop : (stamp != removed) = false := by simp [hk]
        have hquery : (stamp == query) = false := by
          have hne : stamp ≠ query := fun hh => h (hk.symm.trans hh)
          simp [hne]
        simp [List.filter, lookupValue, hdrop, hquery, ih]
      · have hkeep : (stamp != removed) = true := by simp [hk]
        simp [List.filter, lookupValue, hkeep, ih]

/-- Earlier values remain effective for other timestamps. -/
theorem insert_preserves_other_timestamp
    (store : MetricStore) (ts ts' : Timestamp) (value : Value) (h : ts' ≠ ts) :
    lookupValue (insertSample store ts value) ts' = lookupValue store ts' := by
  have hsym : ts ≠ ts' := fun hh => h hh.symm
  have hbeq : (ts == ts') = false := by simp [hsym]
  simp [insertSample, lookupValue, hbeq, lookupValue_filter_ne store ts ts' hsym]

/-- Subsequent writes to the same timestamp shadow the previous value. -/
theorem insert_twice_last_wins (store : MetricStore) (ts : Timestamp)
    (first second : Value) :
    lookupValue (insertSample (insertSample store ts first) ts second) ts = some second := by
  exact insert_last_write_wins (insertSample store ts first) ts second

/-- Counting helper: filtering out a timestamp removes all of its entries. -/
theorem countAt_filter_ne (store : MetricStore) (ts : Timestamp) :
    countAt (store.filter (fun entry => entry.1 != ts)) ts = 0 := by
  induction store with
  | nil => rfl
  | cons head tail ih =>
      rcases head with ⟨stamp, value⟩
      by_cases hk : stamp = ts
      · have hdrop : (stamp != ts) = false := by simp [hk]
        simp [List.filter, hdrop, ih]
      · have hkeep : (stamp != ts) = true := by simp [hk]
        have hcount : (stamp == ts) = false := by simp [hk]
        simp [List.filter, countAt, hkeep, hcount, ih]

/-- `DROP-TIME-01`: duplicate writes collapse to one effective sample per timestamp. -/
theorem insert_dedupes_timestamp (store : MetricStore) (ts : Timestamp) (value : Value) :
    countAt (insertSample store ts value) ts = 1 := by
  simp [insertSample, countAt, countAt_filter_ne]

theorem lookupMetric_filter_ne (state : IngestState) (removed query : Metric)
    (h : removed ≠ query) :
    lookupMetric (state.filter (fun entry => entry.1 != removed)) query =
      lookupMetric state query := by
  induction state with
  | nil => rfl
  | cons head tail ih =>
      rcases head with ⟨name, samples⟩
      by_cases hk : name = removed
      · have hdrop : (name != removed) = false := by simp [hk]
        have hquery : (name == query) = false := by
          have hne : name ≠ query := fun hh => h (hk.symm.trans hh)
          simp [hne]
        simp [List.filter, lookupMetric, hdrop, hquery, ih]
      · have hkeep : (name != removed) = true := by simp [hk]
        simp [List.filter, lookupMetric, hkeep, ih]

/-- Updating a metric sets its sample store. -/
theorem lookupMetric_setMetric_same (state : IngestState) (metric : Metric)
    (store : MetricStore) :
    lookupMetric (setMetric state metric store) metric = store := by
  simp [lookupMetric, setMetric]

/-- Updating one metric does not disturb other metrics. -/
theorem lookupMetric_setMetric_other (state : IngestState) (metric other : Metric)
    (store : MetricStore) (h : other ≠ metric) :
    lookupMetric (setMetric state metric store) other = lookupMetric state other := by
  have hsym : metric ≠ other := fun hh => h hh.symm
  have hbeq : (metric == other) = false := by simp [hsym]
  simp [setMetric, lookupMetric, hbeq, lookupMetric_filter_ne state metric other hsym]

/-- A valid record updates its metric with last-write-wins semantics. -/
theorem applyRecord_valid_updates (state : IngestState) (metric : Metric)
    (ts : Timestamp) (value : Value) :
    lookupValue (lookupMetric (applyRecord state (.valid metric ts value)) metric) ts =
      some value := by
  unfold applyRecord acceptRecord
  rw [lookupMetric_setMetric_same]
  exact insert_last_write_wins (lookupMetric state metric) ts value

/-- A record for one metric preserves every other metric's effective samples. -/
theorem applyRecord_preserves_other_metric (state : IngestState) (metric other : Metric)
    (ts : Timestamp) (value : Value) (h : other ≠ metric) :
    lookupMetric (applyRecord state (.valid metric ts value)) other =
      lookupMetric state other := by
  unfold applyRecord acceptRecord
  rw [lookupMetric_setMetric_other state metric other _ h]

def allAtLeastTime (bound : Timestamp) : List (Timestamp × Value) → Bool
  | [] => true
  | entry :: rest => decide (bound ≤ entry.1) && allAtLeastTime bound rest

theorem allAtLeastTime_mono (a b : Timestamp) (entries : List (Timestamp × Value))
    (h : allAtLeastTime b entries = true) (hab : a ≤ b) :
    allAtLeastTime a entries = true := by
  induction entries with
  | nil => rfl
  | cons entry rest ih =>
      have h' : b ≤ entry.1 ∧ allAtLeastTime b rest = true := by
        simpa [allAtLeastTime] using h
      simp [allAtLeastTime, Int.le_trans hab h'.1, ih h'.2]

theorem isSortedByTime_allAtLeast_rest (head : Timestamp × Value)
    (rest : List (Timestamp × Value))
    (h : isSortedByTime (head :: rest) = true) : allAtLeastTime head.1 rest = true := by
  induction rest generalizing head with
  | nil => rfl
  | cons second tail ih =>
      have h' : head.1 ≤ second.1 ∧ isSortedByTime (second :: tail) = true := by
        simpa [isSortedByTime] using h
      have htail : allAtLeastTime second.1 tail = true := ih second h'.2
      have hmono : allAtLeastTime head.1 tail = true :=
        allAtLeastTime_mono head.1 second.1 tail htail h'.1
      simp [allAtLeastTime, h'.1, hmono]

theorem insertSortedByTime_allAtLeast (entry : Timestamp × Value)
    (entries : List (Timestamp × Value)) (bound : Timestamp)
    (hentries : allAtLeastTime bound entries = true) (hentry : bound ≤ entry.1) :
    allAtLeastTime bound (insertSortedByTime entry entries) = true := by
  induction entries with
  | nil => simp [insertSortedByTime, allAtLeastTime, hentry]
  | cons head tail ih =>
      have h' : bound ≤ head.1 ∧ allAtLeastTime bound tail = true := by
        simpa [allAtLeastTime] using hentries
      by_cases hle : entry.1 ≤ head.1
      · simp [insertSortedByTime, hle, allAtLeastTime, hentry, h'.1, h'.2]
      · have ihs := ih h'.2
        simp [insertSortedByTime, hle, allAtLeastTime, h'.1, ihs]

theorem isSortedByTime_cons_of_allAtLeast (head : Timestamp × Value)
    (rest : List (Timestamp × Value)) (hrest : isSortedByTime rest = true)
    (hall : allAtLeastTime head.1 rest = true) :
    isSortedByTime (head :: rest) = true := by
  cases rest with
  | nil => simp [isSortedByTime]
  | cons second tail =>
      have h' : head.1 ≤ second.1 ∧ allAtLeastTime head.1 tail = true := by
        simpa [allAtLeastTime] using hall
      simp [isSortedByTime, hrest, h'.1]

/-- Sorted insertion preserves sortedness. -/
theorem insertSortedByTime_sorted (entry : Timestamp × Value)
    (store : List (Timestamp × Value)) (h : isSortedByTime store = true) :
    isSortedByTime (insertSortedByTime entry store) = true := by
  induction store with
  | nil => simp [insertSortedByTime, isSortedByTime]
  | cons head tail ih =>
      cases tail with
      | nil =>
          by_cases hle : entry.1 ≤ head.1
          · simp [insertSortedByTime, hle, isSortedByTime]
          · have hle' : head.1 ≤ entry.1 := Int.le_of_lt (Int.not_le.mp hle)
            simp [insertSortedByTime, hle, isSortedByTime, hle']
      | cons second rest =>
          have h' : head.1 ≤ second.1 ∧ isSortedByTime (second :: rest) = true := by
            simpa [isSortedByTime] using h
          by_cases hle : entry.1 ≤ head.1
          · simp [insertSortedByTime, hle, isSortedByTime, h'.1, h'.2]
          · have hbound : head.1 ≤ entry.1 := Int.le_of_lt (Int.not_le.mp hle)
            have htail : isSortedByTime (second :: rest) = true := h'.2
            have ihs := ih htail
            have hall : allAtLeastTime head.1 (second :: rest) = true :=
              isSortedByTime_allAtLeast_rest head (second :: rest) h
            have hallIns : allAtLeastTime head.1 (insertSortedByTime entry (second :: rest)) = true :=
              insertSortedByTime_allAtLeast entry (second :: rest) head.1 hall hbound
            have hins : isSortedByTime (head :: insertSortedByTime entry (second :: rest)) = true :=
              isSortedByTime_cons_of_allAtLeast head _ ihs hallIns
            have hstep : insertSortedByTime entry (head :: second :: rest) =
                head :: insertSortedByTime entry (second :: rest) := by
              simp [insertSortedByTime, hle]
            simpa [hstep] using hins

theorem effectiveSamples_sorted (store : MetricStore) :
    isSortedByTime (effectiveSamples store) = true := by
  unfold effectiveSamples
  induction store with
  | nil => simp [isSortedByTime]
  | cons head tail ih =>
      simp only [List.foldr]
      exact insertSortedByTime_sorted head _ ih

/-! ## Tags (`DROP-TAG-01`, `DROP-TAG-02`) -/

/-- Tag keys are modeled by positions in the lexicographic total order of tag key strings. -/
abbrev TagKey := Nat
abbrev Tag := TagKey × String

inductive RawTagSegment where
  | pair (key : TagKey) (value : String)
  | invalid
  deriving Repr, DecidableEq

def parseTagSegment : RawTagSegment → Option Tag
  | .pair key value => some (key, value)
  | .invalid => none

/-- Any malformed segment invalidates the whole tagged record (`DROP-TAG-02`). -/
def parseTags : List RawTagSegment → Option (List Tag)
  | [] => some []
  | segment :: rest =>
      match parseTagSegment segment, parseTags rest with
      | some tag, some tags => some (tag :: tags)
      | _, _ => none

def setTag (tags : List Tag) (key : TagKey) (value : String) : List Tag :=
  (key, value) :: tags.filter (fun tag => tag.1 != key)

def dedupeLast (tags : List Tag) : List Tag :=
  tags.foldl (fun acc tag => setTag acc tag.1 tag.2) []

def insertSortedByKey (tag : Tag) : List Tag → List Tag
  | [] => [tag]
  | head :: tail =>
      if tag.1 ≤ head.1 then tag :: head :: tail
      else head :: insertSortedByKey tag tail

def sortByKey (tags : List Tag) : List Tag :=
  tags.foldr (fun tag acc => insertSortedByKey tag acc) []

/-- `DROP-TAG-01`: canonical tags are sorted by key after last-write-wins deduplication. -/
def canonicalizeTags (raw : List Tag) : List Tag :=
  sortByKey (dedupeLast raw)

def lookupTag : List Tag → TagKey → Option String
  | [], _ => none
  | tag :: rest, key => if tag.1 == key then some tag.2 else lookupTag rest key

def isSortedByKey : List Tag → Bool
  | [] => true
  | [_] => true
  | a :: b :: rest => decide (a.1 ≤ b.1) && isSortedByKey (b :: rest)

/-- Value of the last occurrence of a key in raw tag order. -/
def lastForKey : List Tag → TagKey → Option String
  | [], _ => none
  | tag :: rest, key => if tag.1 == key then some tag.2 else lastForKey rest key

/-- Selecting series by `seriesByTag` query pairs (`DROP-TAG-02`). -/
def matchesQuery (query : List Tag) (tags : List Tag) : Bool :=
  query.all (fun expected => lookupTag tags expected.1 == some expected.2)

def selectByTags (query : List Tag) (series : List (Metric × List Tag)) :
    List (Metric × List Tag) :=
  series.filter (fun entry => matchesQuery query entry.2)

/-! ### Tag theorems -/

theorem invalid_segment_rejected : parseTagSegment .invalid = none := rfl

theorem invalid_segment_rejects_record (preceding : List RawTagSegment) (rest : List RawTagSegment) :
    parseTags (preceding ++ .invalid :: rest) = none := by
  induction preceding with
  | nil => simp [parseTags, parseTagSegment]
  | cons head tail ih =>
      cases head with
      | pair key value => simp [parseTags, parseTagSegment, ih]
      | invalid => simp [parseTags, parseTagSegment]

theorem lookupTag_setTag_same (tags : List Tag) (key : TagKey) (value : String) :
    lookupTag (setTag tags key value) key = some value := by
  unfold lookupTag setTag
  simp

theorem lookupTag_filter_ne (tags : List Tag) (key other : TagKey) (h : other ≠ key) :
    lookupTag (tags.filter (fun tag => tag.1 != key)) other = lookupTag tags other := by
  induction tags with
  | nil => rfl
  | cons head tail ih =>
      rcases head with ⟨k, v⟩
      by_cases hk : k = key
      · have hdrop : (k != key) = false := by simp [hk]
        have hne : (k == other) = false := by
          have hneq : k ≠ other := fun hh => h (hh.symm.trans hk)
          simp [hneq]
        simp [List.filter, lookupTag, hdrop, hne, ih]
      · have hkeep : (k != key) = true := by simp [hk]
        simp [List.filter, lookupTag, hkeep, ih]

theorem lookupTag_setTag_other (tags : List Tag) (key other : TagKey) (value : String)
    (h : other ≠ key) :
    lookupTag (setTag tags key value) other = lookupTag tags other := by
  unfold setTag
  have hne : (key == other) = false := by
    simp [show key ≠ other from fun hh => h hh.symm]
  simp [lookupTag, hne, lookupTag_filter_ne tags key other h]

theorem lookupTag_insertSortedByKey (tag : Tag) (tags : List Tag) (key : TagKey) :
    lookupTag (insertSortedByKey tag tags) key =
      if tag.1 == key then some tag.2 else lookupTag tags key := by
  induction tags with
  | nil => simp [insertSortedByKey, lookupTag]
  | cons head tail ih =>
      by_cases hle : tag.1 ≤ head.1
      · simp [insertSortedByKey, hle, lookupTag]
      · have hlt : head.1 < tag.1 := Nat.not_le.mp hle
        by_cases htk : tag.1 == key
        · have heq : tag.1 = key := beq_iff_eq.mp htk
          have hhk : head.1 ≠ key := by
            intro hh
            have hbad : key < key := by
              rw [hh, heq] at hlt
              exact hlt
            exact Nat.lt_irrefl key hbad
          have hbeq : (head.1 == key) = false := by simp [hhk]
          simp [insertSortedByKey, hle, lookupTag, hbeq, htk, ih]
        · simp [insertSortedByKey, hle, lookupTag, htk, ih]

theorem lookupTag_sortByKey (tags : List Tag) (key : TagKey) :
    lookupTag (sortByKey tags) key = lookupTag tags key := by
  unfold sortByKey
  induction tags with
  | nil => simp [lookupTag]
  | cons head tail ih =>
      simp only [List.foldr]
      rw [lookupTag_insertSortedByKey]
      by_cases hk : head.1 == key
      · simp [lookupTag, hk]
      · simp [lookupTag, hk, ih]

/-- `DROP-TAG-01`: on duplicate tag keys, the last value in the submitted name wins. -/
theorem canonical_last_duplicate_wins (raw : List Tag) (key : TagKey) (value : String) :
    lookupTag (canonicalizeTags (raw ++ [(key, value)])) key = some value := by
  unfold canonicalizeTags
  rw [lookupTag_sortByKey]
  unfold dedupeLast
  rw [List.foldl_append]
  simp only [List.foldl]
  exact lookupTag_setTag_same _ key value

/-- `DROP-TAG-01`: canonical tag output is sorted by key. -/
def allAtLeast (bound : TagKey) : List Tag → Bool
  | [] => true
  | tag :: rest => decide (bound ≤ tag.1) && allAtLeast bound rest

theorem allAtLeast_mono (a b : TagKey) (tags : List Tag)
    (h : allAtLeast b tags = true) (hab : a ≤ b) : allAtLeast a tags = true := by
  induction tags with
  | nil => simp [allAtLeast]
  | cons tag rest ih =>
      simp [allAtLeast] at h ⊢
      exact ⟨Nat.le_trans hab h.1, ih h.2⟩

theorem isSortedByKey_allAtLeast_rest (head : Tag) (rest : List Tag)
    (h : isSortedByKey (head :: rest) = true) : allAtLeast head.1 rest = true := by
  induction rest generalizing head with
  | nil => simp [allAtLeast]
  | cons second tail ih =>
      have h' := h
      simp [isSortedByKey] at h'
      have htail : allAtLeast second.1 tail = true := ih second h'.2
      have hmono : allAtLeast head.1 tail = true := allAtLeast_mono head.1 second.1 tail htail h'.1
      simp [allAtLeast, h'.1, hmono]

theorem insertSortedByKey_allAtLeast (tag : Tag) (tags : List Tag) (bound : TagKey)
    (htags : allAtLeast bound tags = true) (htag : bound ≤ tag.1) :
    allAtLeast bound (insertSortedByKey tag tags) = true := by
  induction tags with
  | nil => simp [insertSortedByKey, allAtLeast, htag]
  | cons head tail ih =>
      have htags' : bound ≤ head.1 ∧ allAtLeast bound tail = true := by
        simpa [allAtLeast] using htags
      by_cases hle : tag.1 ≤ head.1
      · simp [insertSortedByKey, hle, allAtLeast, htag, htags'.1, htags'.2]
      · have ihs := ih htags'.2
        simp [insertSortedByKey, hle, allAtLeast, htags'.1, ihs]

theorem insertSortedByKey_ne_nil (tag : Tag) (tags : List Tag) :
    insertSortedByKey tag tags ≠ [] := by
  cases tags with
  | nil => simp [insertSortedByKey]
  | cons head tail =>
      unfold insertSortedByKey
      split <;> simp

theorem isSortedByKey_cons_of_allAtLeast (head : Tag) (rest : List Tag)
    (hrest : isSortedByKey rest = true) (hall : allAtLeast head.1 rest = true) :
    isSortedByKey (head :: rest) = true := by
  cases rest with
  | nil => simp [isSortedByKey]
  | cons second tail =>
      have h' : head.1 ≤ second.1 ∧ allAtLeast head.1 tail = true := by
        simpa [allAtLeast] using hall
      simp [isSortedByKey, hrest, h'.1]

theorem insertSortedByKey_sorted (tag : Tag) (tags : List Tag)
    (h : isSortedByKey tags = true) : isSortedByKey (insertSortedByKey tag tags) = true := by
  induction tags with
  | nil => simp [insertSortedByKey, isSortedByKey]
  | cons head tail ih =>
      cases tail with
      | nil =>
          by_cases hle : tag.1 ≤ head.1
          · simp [insertSortedByKey, hle, isSortedByKey]
          · have hle' : head.1 ≤ tag.1 := Nat.le_of_lt (Nat.not_le.mp hle)
            simp [insertSortedByKey, hle, isSortedByKey, hle']
      | cons second rest =>
          have h' : head.1 ≤ second.1 ∧ isSortedByKey (second :: rest) = true := by
            simpa [isSortedByKey] using h
          by_cases hle : tag.1 ≤ head.1
          · simp [insertSortedByKey, hle, isSortedByKey, h'.1, h'.2]
          · have hbound : head.1 ≤ tag.1 := Nat.le_of_lt (Nat.not_le.mp hle)
            have htail : isSortedByKey (second :: rest) = true := h'.2
            have ihs := ih htail
            have hall : allAtLeast head.1 (second :: rest) = true :=
              isSortedByKey_allAtLeast_rest head (second :: rest) h
            have hallIns : allAtLeast head.1 (insertSortedByKey tag (second :: rest)) = true :=
              insertSortedByKey_allAtLeast tag (second :: rest) head.1 hall hbound
            have hins : isSortedByKey (head :: insertSortedByKey tag (second :: rest)) = true :=
              isSortedByKey_cons_of_allAtLeast head _ ihs hallIns
            have hstep : insertSortedByKey tag (head :: second :: rest) =
                head :: insertSortedByKey tag (second :: rest) := by
              simp [insertSortedByKey, hle]
            simpa [hstep] using hins

theorem sortByKey_sorted (tags : List Tag) : isSortedByKey (sortByKey tags) = true := by
  unfold sortByKey
  induction tags with
  | nil => simp [isSortedByKey]
  | cons head tail ih =>
      simp only [List.foldr]
      exact insertSortedByKey_sorted head _ ih

theorem canonical_sorted (raw : List Tag) : isSortedByKey (canonicalizeTags raw) = true := by
  exact sortByKey_sorted (dedupeLast raw)

/-- `DROP-TAG-02`: `seriesByTag` keeps exactly the series whose canonical tags match the query. -/
theorem selectByTags_mem_iff (query : List Tag) (series : List (Metric × List Tag))
    (entry : Metric × List Tag) :
    entry ∈ selectByTags query series ↔ entry ∈ series ∧ matchesQuery query entry.2 = true := by
  unfold selectByTags
  rw [List.mem_filter]

/-! ## Time model (`DROP-TIME-02`, `DROP-TIME-03`, `DROP-API-02`) -/

/-- Query windows are half-open on the left and closed on the right: `(lo, hi]`. -/
def inWindow (lo hi ts : Timestamp) : Bool :=
  decide (lo < ts) && decide (ts ≤ hi)

/-- Reference retention window: 24 hours. -/
def RetentionSeconds : Int := 86400

def withinRetention (now ts : Timestamp) : Bool :=
  decide (now - RetentionSeconds ≤ ts)

/-- A point is render-visible only when it is in the query window, retained, and not in the future. -/
def renderVisible (now lo hi ts : Timestamp) : Bool :=
  inWindow lo hi ts && withinRetention now ts && decide (ts ≤ now)

/-- Grid offsets from `start` through `hi` at 60-second steps. -/
def gridOffsets (start hi : Timestamp) : List Timestamp :=
  if start > hi then []
  else
    let count := ((hi - start) / 60).toNat + 1
    (List.range count).map (fun k => start + Int.ofNat k * 60)

/-- First step-aligned slot strictly after an aligned `lo` bound. -/
def alignedGridStart (lo : Timestamp) : Timestamp := lo + 60

/-- Slots of the aligned window grid from `lo + 60` through `hi` inclusive. -/
def windowGridOffsets (lo hi : Timestamp) : List Timestamp :=
  gridOffsets (alignedGridStart lo) hi

def storedInWindow (lo hi : Timestamp) (store : MetricStore) : List (Timestamp × Value) :=
  (effectiveSamples store).filter (fun entry => inWindow lo hi entry.1)

/-- Whisper fetch bounds: a window is queryable unless it is entirely in the
future or entirely older than the retention archive. -/
def queryableWindow (now lo hi : Timestamp) : Bool :=
  decide (lo ≤ now) && decide (now - RetentionSeconds ≤ hi)

/-- Whisper clips a window whose `from` precedes the retention archive. -/
def effectiveLo (now lo : Timestamp) : Timestamp :=
  if lo < now - RetentionSeconds then now - RetentionSeconds else lo

/-- Render output grid: an existing series renders the full aligned grid from
the first aligned slot strictly after `from` through `hi` (leading and missing
steps are `none`/`null`), even when the window contains no stored samples;
windows outside the retention/future fetch bounds return no series. -/
def renderGrid (now lo hi : Timestamp) (store : MetricStore) :
    List (Timestamp × Option Value) :=
  if queryableWindow now lo hi then
    (gridOffsets (alignedGridStart (effectiveLo now lo)) hi).map (fun ts =>
      (ts,
        if withinRetention now ts && decide (ts ≤ now) then
          lookupValue store ts
        else
          none))
  else
    []

section TimeTheorems

theorem lo_boundary_excluded (lo hi : Timestamp) :
    inWindow lo hi lo = false := by
  unfold inWindow
  simp

theorem hi_boundary_included (lo hi : Timestamp) (h : lo < hi) :
    inWindow lo hi hi = true := by
  unfold inWindow
  simp [h]

theorem above_hi_excluded (lo hi ts : Timestamp) (h : hi < ts) :
    inWindow lo hi ts = false := by
  unfold inWindow
  have hnot : ¬ ts ≤ hi := Int.not_le.mpr h
  simp [hnot]

/-- `DROP-TIME-03`: a future-dated sample cannot be rendered in any query window. -/
theorem future_sample_not_visible (now lo hi ts : Timestamp) (h : now < ts) :
    renderVisible now lo hi ts = false := by
  unfold renderVisible
  have hnot : ¬ ts ≤ now := Int.not_le.mpr h
  simp [hnot]

/-- `DROP-TIME-02`: a sample older than the 24-hour retention archive cannot be rendered. -/
theorem old_sample_not_visible (now lo hi ts : Timestamp)
    (h : ts < now - RetentionSeconds) :
    renderVisible now lo hi ts = false := by
  unfold renderVisible withinRetention
  have hnot : ¬ now - RetentionSeconds ≤ ts := Int.not_le.mpr h
  simp [hnot]

/-- Ingesting a point older than the archive cannot change the effective value at a recent timestamp. -/
theorem old_ingest_preserves_recent_value (store : MetricStore) (now ts recent : Timestamp)
    (value : Value) (_h_old : ts < now - RetentionSeconds) (h_recent : recent ≠ ts) :
    lookupValue (insertSample store ts value) recent = lookupValue store recent :=
  insert_preserves_other_timestamp store ts recent value h_recent

theorem grid_offsets_example :
    gridOffsets (-240) 0 = [-240, -180, -120, -60, 0] := by
  decide

/-- `DROP-API-02`: the aligned grid starts at the first slot after `from`, so
the fixture query `(-300, 0]` starts at `-240`. -/
theorem window_grid_offsets_example :
    windowGridOffsets (-300) 0 = [-240, -180, -120, -60, 0] := by
  decide

/-- `DROP-API-02`: an existing series over an empty-data window renders the
aligned grid of `null` datapoints rather than no series. -/
theorem empty_data_window_renders_aligned_null_grid :
    renderGrid 1000 (-300) 0 [(-360, 10)] =
      [(-240, none), (-180, none), (-120, none), (-60, none), (0, none)] := by
  decide

/-- `DROP-API-02`: leading steps before the first stored sample are emitted as
`null` rather than omitted. -/
theorem leading_null_grid_example :
    renderGrid 1000 (-300) 0 [(-180, 10), (0, 30)] =
      [(-240, none), (-180, some 10), (-120, none), (-60, none), (0, some 30)] := by
  decide

/-- `DROP-API-02`: a collapsed same-step window keeps the single aligned slot
(the oracle's single `null` datapoint for an existing series). -/
theorem existing_series_single_null_window_example :
    renderGrid 1000 240 300 [(-360, 10)] = [(300, none)] := by
  decide

/-- `DROP-API-02`: a window entirely older than the retention archive returns
no series, matching Whisper's fetch bounds. -/
theorem retention_outside_window_renders_empty_example :
    renderGrid 1000 (-108000) (-86400) [(-100, 10)] = [] := by
  decide

theorem render_grid_null_padding_example :
    renderGrid 1000 (-300) 0 [(-240, 10), (0, 30)] =
      [(-240, some 10), (-180, none), (-120, none), (-60, none), (0, some 30)] := by
  decide

end TimeTheorems

end Contract
