package synthetic.smt8;

public record TestResult(
    String name, double measured, double lowLimit, double highLimit, boolean passed) {}