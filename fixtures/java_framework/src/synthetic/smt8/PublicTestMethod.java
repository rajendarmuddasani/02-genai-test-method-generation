package synthetic.smt8;

public abstract class PublicTestMethod {
  public abstract TestResult execute();

  protected final TestResult evaluate(String name, double measured, double low, double high) {
    return new TestResult(name, measured, low, high, measured >= low && measured <= high);
  }
}