package synthetic.smt8;

public interface MeasurementApi {
  double measureVoltage(String pin, double forceValue, int samples);

  double measureLeakage(String pin, double forceValue, int samples);

  boolean executeFunctional(String pin, boolean forceEnabled, int samples);
}