#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

#include "tokenx_c2c/order_book.hpp"
#include "tokenx_c2c/settlement_engine.hpp"
#include "tokenx_c2c/types.hpp"
#include "tokenx_c2c/valuation.hpp"

namespace {

using namespace tokenx::c2c;

class PyRef {
 public:
  explicit PyRef(PyObject* ptr = nullptr) : ptr_(ptr) {}
  ~PyRef() { Py_XDECREF(ptr_); }
  PyRef(const PyRef&) = delete;
  PyRef& operator=(const PyRef&) = delete;
  PyRef(PyRef&& other) noexcept : ptr_(other.ptr_) { other.ptr_ = nullptr; }
  PyRef& operator=(PyRef&& other) noexcept {
    if (this != &other) {
      Py_XDECREF(ptr_);
      ptr_ = other.ptr_;
      other.ptr_ = nullptr;
    }
    return *this;
  }
  PyObject* get() const { return ptr_; }
  PyObject* release() {
    PyObject* tmp = ptr_;
    ptr_ = nullptr;
    return tmp;
  }
  explicit operator bool() const { return ptr_ != nullptr; }

 private:
  PyObject* ptr_;
};

bool dict_set_steal(PyObject* dict, const char* key, PyObject* val) {
  if (!val) {
    return false;
  }
  int rc = PyDict_SetItemString(dict, key, val);
  Py_DECREF(val);
  return rc == 0;
}

std::string require_str_attr(PyObject* dict, const char* key) {
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || !PyUnicode_Check(val)) {
    throw std::invalid_argument(std::string("missing or non-string field: ") + key);
  }
  const char* s = PyUnicode_AsUTF8(val);
  if (!s) {
    throw std::invalid_argument(std::string("invalid UTF-8 field: ") + key);
  }
  return std::string(s);
}

std::int64_t require_i64_attr(PyObject* dict, const char* key) {
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val) {
    throw std::invalid_argument(std::string("missing integer field: ") + key);
  }
  long long v = PyLong_AsLongLong(val);
  if (v == -1 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid integer field: ") + key);
  }
  return static_cast<std::int64_t>(v);
}

std::int64_t optional_i64_attr(PyObject* dict, const char* key, std::int64_t fallback) {
  if (!dict || dict == Py_None) {
    return fallback;
  }
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) {
    return fallback;
  }
  long long v = PyLong_AsLongLong(val);
  if (v == -1 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid integer field: ") + key);
  }
  return static_cast<std::int64_t>(v);
}

double optional_f64_attr(PyObject* dict, const char* key, double fallback) {
  if (!dict || dict == Py_None) {
    return fallback;
  }
  PyObject* val = PyDict_GetItemString(dict, key);
  if (!val || val == Py_None) {
    return fallback;
  }
  double v = PyFloat_AsDouble(val);
  if (v == -1.0 && PyErr_Occurred()) {
    PyErr_Clear();
    throw std::invalid_argument(std::string("invalid float field: ") + key);
  }
  return v;
}

WeeklyValuationParams parse_weekly_params(PyObject* params_obj) {
  WeeklyValuationParams params;
  if (!params_obj || params_obj == Py_None) {
    return params;
  }
  if (!PyDict_Check(params_obj)) {
    throw std::invalid_argument("params must be a dict or None");
  }
  params.tasks_per_hour = optional_f64_attr(params_obj, "tasks_per_hour", params.tasks_per_hour);
  params.value_per_task_fen = optional_i64_attr(params_obj, "value_per_task_fen", params.value_per_task_fen);
  params.fixed_cost_fen = optional_i64_attr(params_obj, "fixed_cost_fen", params.fixed_cost_fen);

  PyObject* scenarios_obj = PyDict_GetItemString(params_obj, "scenarios");
  if (scenarios_obj && scenarios_obj != Py_None) {
    if (!PyList_Check(scenarios_obj) && !PyTuple_Check(scenarios_obj)) {
      throw std::invalid_argument("scenarios must be a sequence");
    }
    PyRef seq(PySequence_Fast(scenarios_obj, "scenarios must be a sequence"));
    if (!seq) {
      throw std::invalid_argument("failed to iterate scenarios");
    }
    params.scenarios.clear();
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    for (Py_ssize_t i = 0; i < n; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(seq.get(), i);
      if (!PyDict_Check(item)) {
        throw std::invalid_argument("each scenario must be a dict");
      }
      WeeklyScenario sc;
      sc.name = require_str_attr(item, "name");
      sc.cost_bp = require_i64_attr(item, "cost_bp");
      sc.prob_bps = require_i64_attr(item, "prob_bps");
      params.scenarios.push_back(std::move(sc));
    }
  }
  return params;
}

FixedValuationParams parse_fixed_params(PyObject* params_obj) {
  FixedValuationParams params;
  if (!params_obj || params_obj == Py_None) {
    return params;
  }
  if (!PyDict_Check(params_obj)) {
    throw std::invalid_argument("params must be a dict or None");
  }
  params.value_per_1000_points_fen =
      optional_i64_attr(params_obj, "value_per_1000_points_fen", params.value_per_1000_points_fen);
  params.max_points_per_hour =
      optional_i64_attr(params_obj, "max_points_per_hour", params.max_points_per_hour);
  params.fixed_cost_fen =
      optional_i64_attr(params_obj, "fixed_cost_fen", params.fixed_cost_fen);
  return params;
}

PyObject* valuation_to_pydict(const ValuationResult& r) {
  PyRef out(PyDict_New());
  if (!out) return nullptr;

  const char* ctype = (r.contract_type == ContractType::WEEKLY) ? "WEEKLY" : "FIXED";
  if (!dict_set_steal(out.get(), "contract_type", PyUnicode_FromString(ctype))) return nullptr;
  if (!dict_set_steal(out.get(), "available_units", PyLong_FromLongLong(r.available_units))) return nullptr;
  if (!dict_set_steal(out.get(), "available_minutes", PyLong_FromLongLong(r.available_minutes))) return nullptr;
  if (!dict_set_steal(out.get(), "ask_price_fen", PyLong_FromLongLong(r.ask_price_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "gross_expected_value_fen", PyLong_FromLongLong(r.gross_expected_value_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "max_bid_fen", PyLong_FromLongLong(r.max_bid_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "conservative_gross_value_fen", PyLong_FromLongLong(r.conservative_gross_value_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "conservative_max_bid_fen", PyLong_FromLongLong(r.conservative_max_bid_fen)))
    return nullptr;
  if (!dict_set_steal(out.get(), "expected_profit_fen", PyLong_FromLongLong(r.expected_profit_fen))) return nullptr;
  if (!dict_set_steal(out.get(), "expected_usable_units", PyFloat_FromDouble(r.expected_usable_units)))
    return nullptr;
  if (!dict_set_steal(out.get(), "expected_tasks", PyFloat_FromDouble(r.expected_tasks))) return nullptr;

  PyRef scenarios_list(PyList_New(static_cast<Py_ssize_t>(r.scenarios.size())));
  if (!scenarios_list) return nullptr;
  for (std::size_t i = 0; i < r.scenarios.size(); ++i) {
    const auto& sc = r.scenarios[i];
    PyRef d(PyDict_New());
    if (!d) return nullptr;
    if (!dict_set_steal(d.get(), "name", PyUnicode_FromString(sc.name.c_str()))) return nullptr;
    if (!dict_set_steal(d.get(), "cost_bp", PyLong_FromLongLong(sc.cost_bp))) return nullptr;
    if (!dict_set_steal(d.get(), "prob_bps", PyLong_FromLongLong(sc.prob_bps))) return nullptr;
    if (!dict_set_steal(d.get(), "tasks", PyLong_FromLongLong(sc.tasks))) return nullptr;
    if (!dict_set_steal(d.get(), "usable_units", PyLong_FromLongLong(sc.usable_units))) return nullptr;
    if (!dict_set_steal(d.get(), "gross_value_fen", PyLong_FromLongLong(sc.gross_value_fen))) return nullptr;
    PyList_SET_ITEM(scenarios_list.get(), static_cast<Py_ssize_t>(i), d.release());
  }
  if (!dict_set_steal(out.get(), "scenarios", scenarios_list.release())) return nullptr;
  return out.release();
}

PyObject* curve_to_pylist(const std::vector<CurvePoint>& curve) {
  PyRef list(PyList_New(static_cast<Py_ssize_t>(curve.size())));
  if (!list) return nullptr;
  for (std::size_t i = 0; i < curve.size(); ++i) {
    const auto& p = curve[i];
    PyRef d(PyDict_New());
    if (!d) return nullptr;
    if (!dict_set_steal(d.get(), "minutes", PyLong_FromLongLong(p.minutes))) return nullptr;
    if (!dict_set_steal(d.get(), "max_bid_fen", PyLong_FromLongLong(p.max_bid_fen))) return nullptr;
    if (!dict_set_steal(d.get(), "conservative_max_bid_fen", PyLong_FromLongLong(p.conservative_max_bid_fen)))
      return nullptr;
    if (!dict_set_steal(d.get(), "expected_profit_fen", PyLong_FromLongLong(p.expected_profit_fen))) return nullptr;
    if (!dict_set_steal(d.get(), "expected_usable_units", PyFloat_FromDouble(p.expected_usable_units))) return nullptr;
    PyList_SET_ITEM(list.get(), static_cast<Py_ssize_t>(i), d.release());
  }
  return list.release();
}

PyObject* py_value_weekly(PyObject* /*self*/, PyObject* args) {
  long long available_bp = 0;
  long long available_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(args, "LLL|O", &available_bp, &available_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_weekly_params(params_obj);
    auto res = evaluate_weekly(available_bp, available_minutes, ask_price_fen, params);
    return valuation_to_pydict(res);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_weekly_curve(PyObject* /*self*/, PyObject* args) {
  long long available_bp = 0;
  long long max_minutes = 0;
  long long step_minutes = 15;
  long long highlight_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(
          args, "LLLLL|O", &available_bp, &max_minutes, &step_minutes, &highlight_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_weekly_params(params_obj);
    auto curve = build_weekly_curve(available_bp, max_minutes, step_minutes, highlight_minutes, ask_price_fen, params);
    return curve_to_pylist(curve);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_fixed(PyObject* /*self*/, PyObject* args) {
  long long available_points = 0;
  long long available_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(args, "LLL|O", &available_points, &available_minutes, &ask_price_fen, &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_fixed_params(params_obj);
    auto res = evaluate_fixed(available_points, available_minutes, ask_price_fen, params);
    return valuation_to_pydict(res);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_value_fixed_curve(PyObject* /*self*/, PyObject* args) {
  long long available_points = 0;
  long long max_minutes = 0;
  long long step_minutes = 15;
  long long highlight_minutes = 0;
  long long ask_price_fen = 0;
  PyObject* params_obj = Py_None;
  if (!PyArg_ParseTuple(
          args,
          "LLLLL|O",
          &available_points,
          &max_minutes,
          &step_minutes,
          &highlight_minutes,
          &ask_price_fen,
          &params_obj)) {
    return nullptr;
  }
  try {
    auto params = parse_fixed_params(params_obj);
    auto curve = build_fixed_curve(available_points, max_minutes, step_minutes, highlight_minutes, ask_price_fen, params);
    return curve_to_pylist(curve);
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_rank_sell_orders(PyObject* /*self*/, PyObject* args) {
  PyObject* seq_obj = nullptr;
  if (!PyArg_ParseTuple(args, "O", &seq_obj)) {
    return nullptr;
  }
  try {
    PyRef seq(PySequence_Fast(seq_obj, "orders must be a sequence"));
    if (!seq) return nullptr;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(seq.get());
    std::vector<OrderBookEntry> entries;
    entries.reserve(static_cast<std::size_t>(n));
    for (Py_ssize_t i = 0; i < n; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(seq.get(), i);
      if (!PyDict_Check(item)) {
        throw std::invalid_argument("each order entry must be a dict");
      }
      OrderBookEntry e;
      e.order_id = require_str_attr(item, "order_id");
      e.plan_id = require_str_attr(item, "plan_id");
      std::string ctype = require_str_attr(item, "contract_type");
      e.contract_type = (ctype == "WEEKLY") ? ContractType::WEEKLY : ContractType::FIXED;
      e.quantity_units = require_i64_attr(item, "quantity_units");
      e.quota_expires_at_s = require_i64_attr(item, "quota_expires_at_s");
      e.ask_price_fen = require_i64_attr(item, "ask_price_fen");
      e.created_at_ms = require_i64_attr(item, "created_at_ms");
      entries.push_back(std::move(e));
    }
    auto ranked = rank_sell_orders(std::move(entries));
    PyRef out(PyList_New(static_cast<Py_ssize_t>(ranked.size())));
    if (!out) return nullptr;
    for (std::size_t i = 0; i < ranked.size(); ++i) {
      PyRef d(PyDict_New());
      if (!d) return nullptr;
      if (!dict_set_steal(d.get(), "order_id", PyUnicode_FromString(ranked[i].order_id.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "spec_key", PyUnicode_FromString(ranked[i].spec_key.c_str()))) return nullptr;
      if (!dict_set_steal(d.get(), "spec_rank", PyLong_FromLong(ranked[i].spec_rank))) return nullptr;
      PyList_SET_ITEM(out.get(), static_cast<Py_ssize_t>(i), d.release());
    }
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_compute_delivery_deadline(PyObject* /*self*/, PyObject* args) {
  long long accepted_at_s = 0;
  long long quota_expires_at_s = 0;
  long long min_remaining_s = 0;
  long long max_wait_s = kMaxDeliveryWaitSeconds;
  if (!PyArg_ParseTuple(args, "LLL|L", &accepted_at_s, &quota_expires_at_s, &min_remaining_s, &max_wait_s)) {
    return nullptr;
  }
  auto res = compute_delivery_deadline(accepted_at_s, quota_expires_at_s, min_remaining_s, max_wait_s);
  PyRef out(PyDict_New());
  if (!out) return nullptr;
  if (!dict_set_steal(out.get(), "accepted", PyBool_FromLong(res.accepted ? 1 : 0))) return nullptr;
  if (!dict_set_steal(out.get(), "error_code", PyUnicode_FromString(res.error_code.c_str()))) return nullptr;
  if (!dict_set_steal(out.get(), "error_message", PyUnicode_FromString(res.error_message.c_str()))) return nullptr;
  if (!dict_set_steal(out.get(), "delivery_deadline_at_s", PyLong_FromLongLong(res.delivery_deadline_at_s)))
    return nullptr;
  if (!dict_set_steal(out.get(), "effective_remaining_s", PyLong_FromLongLong(res.effective_remaining_s)))
    return nullptr;
  return out.release();
}

PyObject* py_verify_settlement(PyObject* /*self*/, PyObject* args) {
  PyObject* payload = nullptr;
  if (!PyArg_ParseTuple(args, "O", &payload)) {
    return nullptr;
  }
  try {
    if (!PyDict_Check(payload)) {
      throw std::invalid_argument("settlement check payload must be a dict");
    }
    SettlementCheckInput in;
    in.now_s = require_i64_attr(payload, "now_s");
    in.delivery_deadline_at_s = require_i64_attr(payload, "delivery_deadline_at_s");
    in.expected_original_units = require_i64_attr(payload, "expected_original_units");
    in.actual_original_units = require_i64_attr(payload, "actual_original_units");
    in.expected_quantity_units = require_i64_attr(payload, "expected_quantity_units");
    in.actual_deliverable_units = require_i64_attr(payload, "actual_deliverable_units");
    in.expected_plan_tier = require_str_attr(payload, "expected_plan_tier");
    in.actual_plan_tier = require_str_attr(payload, "actual_plan_tier");
    in.expected_shared_pool_key = require_str_attr(payload, "expected_shared_pool_key");
    in.actual_shared_pool_key = require_str_attr(payload, "actual_shared_pool_key");
    in.expected_cycle_id = require_str_attr(payload, "expected_cycle_id");
    in.actual_cycle_id = require_str_attr(payload, "actual_cycle_id");
    in.expected_rule_version = require_str_attr(payload, "expected_rule_version");
    in.actual_rule_version = require_str_attr(payload, "actual_rule_version");
    in.expected_quota_expires_at_s = require_i64_attr(payload, "expected_quota_expires_at_s");
    in.actual_quota_expires_at_s = require_i64_attr(payload, "actual_quota_expires_at_s");

    auto res = verify_settlement(in);
    PyRef out(PyDict_New());
    if (!out) return nullptr;
    if (!dict_set_steal(out.get(), "passed", PyBool_FromLong(res.passed ? 1 : 0))) return nullptr;
    if (!dict_set_steal(out.get(), "failure_code", PyUnicode_FromString(res.failure_code.c_str()))) return nullptr;
    if (!dict_set_steal(out.get(), "failure_reason", PyUnicode_FromString(res.failure_reason.c_str()))) return nullptr;

    PyRef checks(PyList_New(static_cast<Py_ssize_t>(res.checks.size())));
    if (!checks) return nullptr;
    for (std::size_t i = 0; i < res.checks.size(); ++i) {
      const auto& c = res.checks[i];
      PyRef item(PyDict_New());
      if (!item) return nullptr;
      if (!dict_set_steal(item.get(), "code", PyUnicode_FromString(c.code.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "label", PyUnicode_FromString(c.label.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "passed", PyBool_FromLong(c.passed ? 1 : 0))) return nullptr;
      if (!dict_set_steal(item.get(), "expected", PyUnicode_FromString(c.expected.c_str()))) return nullptr;
      if (!dict_set_steal(item.get(), "actual", PyUnicode_FromString(c.actual.c_str()))) return nullptr;
      PyList_SET_ITEM(checks.get(), static_cast<Py_ssize_t>(i), item.release());
    }
    if (!dict_set_steal(out.get(), "checks", checks.release())) return nullptr;
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyObject* py_verify_conservation(PyObject* /*self*/, PyObject* args) {
  long long initial_total_cash_fen = 0;
  PyObject* wallets_obj = nullptr;
  PyObject* lots_obj = nullptr;
  if (!PyArg_ParseTuple(args, "LOO", &initial_total_cash_fen, &wallets_obj, &lots_obj)) {
    return nullptr;
  }
  try {
    PyRef wseq(PySequence_Fast(wallets_obj, "wallets must be a sequence"));
    PyRef lseq(PySequence_Fast(lots_obj, "lots must be a sequence"));
    if (!wseq || !lseq) return nullptr;

    std::vector<WalletSnapshot> wallets;
    Py_ssize_t nw = PySequence_Fast_GET_SIZE(wseq.get());
    wallets.reserve(static_cast<std::size_t>(nw));
    for (Py_ssize_t i = 0; i < nw; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(wseq.get(), i);
      if (!PyDict_Check(item)) throw std::invalid_argument("wallet item must be dict");
      wallets.push_back(WalletSnapshot{
          require_str_attr(item, "user_id"),
          require_i64_attr(item, "available_fen"),
          require_i64_attr(item, "frozen_fen"),
      });
    }

    std::vector<LotSnapshot> lots;
    Py_ssize_t nl = PySequence_Fast_GET_SIZE(lseq.get());
    lots.reserve(static_cast<std::size_t>(nl));
    for (Py_ssize_t i = 0; i < nl; ++i) {
      PyObject* item = PySequence_Fast_GET_ITEM(lseq.get(), i);
      if (!PyDict_Check(item)) throw std::invalid_argument("lot item must be dict");
      lots.push_back(LotSnapshot{
          require_str_attr(item, "lot_id"),
          require_i64_attr(item, "initial_units"),
          require_i64_attr(item, "seller_available_units"),
          require_i64_attr(item, "frozen_units"),
          require_i64_attr(item, "buyer_available_units"),
          require_i64_attr(item, "consumed_units"),
          require_i64_attr(item, "expired_units"),
      });
    }

    auto res = verify_conservation(initial_total_cash_fen, wallets, lots);
    PyRef out(PyDict_New());
    if (!out) return nullptr;
    if (!dict_set_steal(out.get(), "ok", PyBool_FromLong(res.ok ? 1 : 0))) return nullptr;
    if (!dict_set_steal(out.get(), "initial_total_cash_fen", PyLong_FromLongLong(res.initial_total_cash_fen)))
      return nullptr;
    if (!dict_set_steal(out.get(), "total_available_cash_fen", PyLong_FromLongLong(res.total_available_cash_fen)))
      return nullptr;
    if (!dict_set_steal(out.get(), "total_frozen_cash_fen", PyLong_FromLongLong(res.total_frozen_cash_fen)))
      return nullptr;

    PyRef viol(PyList_New(static_cast<Py_ssize_t>(res.violations.size())));
    if (!viol) return nullptr;
    for (std::size_t i = 0; i < res.violations.size(); ++i) {
      PyList_SET_ITEM(viol.get(), static_cast<Py_ssize_t>(i), PyUnicode_FromString(res.violations[i].c_str()));
    }
    if (!dict_set_steal(out.get(), "violations", viol.release())) return nullptr;
    return out.release();
  } catch (const std::exception& ex) {
    PyErr_SetString(PyExc_ValueError, ex.what());
    return nullptr;
  }
}

PyMethodDef kCoreMethods[] = {
    {"value_weekly", py_value_weekly, METH_VARARGS, "Evaluate WEEKLY bp quota valuation."},
    {"value_weekly_curve", py_value_weekly_curve, METH_VARARGS, "Build WEEKLY valuation vs time curve."},
    {"value_fixed", py_value_fixed, METH_VARARGS, "Evaluate FIXED point quota valuation."},
    {"value_fixed_curve", py_value_fixed_curve, METH_VARARGS, "Build FIXED valuation vs time curve."},
    {"rank_sell_orders", py_rank_sell_orders, METH_VARARGS, "Rank open sell orders by price-time priority."},
    {"compute_delivery_deadline", py_compute_delivery_deadline, METH_VARARGS, "Compute delivery deadline D."},
    {"verify_settlement", py_verify_settlement, METH_VARARGS, "Verify 7 delivery settlement conditions."},
    {"verify_conservation", py_verify_conservation, METH_VARARGS, "Verify cash and quota conservation."},
    {nullptr, nullptr, 0, nullptr},
};

struct PyModuleDef kCoreModule = {
    PyModuleDef_HEAD_INIT,
    "_tokenx_c2c_core",
    "TokenX v0.1 C++20 C2C Quota Market Deterministic Trading Kernel",
    -1,
    kCoreMethods,
    nullptr,
    nullptr,
    nullptr,
    nullptr,
};

}  // namespace

PyMODINIT_FUNC PyInit__tokenx_c2c_core(void) {
  return PyModule_Create(&kCoreModule);
}
