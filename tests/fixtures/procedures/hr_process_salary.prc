CREATE OR REPLACE PROCEDURE HR.PROCESS_SALARY_ADJUSTMENT (
    p_employee_id  IN NUMBER,
    p_adjustment   IN NUMBER,
    p_reason       IN VARCHAR2
) IS
    v_current_salary  NUMBER(10,2);
    v_new_salary      NUMBER(10,2);
    v_employee_name   VARCHAR2(100);
    v_hire_date       DATE;
    v_dept_id         NUMBER;
BEGIN
    -- Fetch current employee data
    SELECT salary, first_name || ' ' || last_name, hire_date, department_id
    INTO v_current_salary, v_employee_name, v_hire_date, v_dept_id
    FROM HR.EMPLOYEES
    WHERE employee_id = p_employee_id
    AND ROWNUM = 1;

    -- Calculate new salary
    v_new_salary := v_current_salary + NVL(p_adjustment, 0);

    IF v_new_salary <= 0 THEN
        RAISE_APPLICATION_ERROR(-20001, 'Salary cannot be zero or negative for employee: ' || TO_CHAR(p_employee_id));
    END IF;

    -- Update salary
    UPDATE HR.EMPLOYEES
    SET salary = v_new_salary,
        last_modified = SYSDATE
    WHERE employee_id = p_employee_id;

    -- Log the adjustment
    INSERT INTO HR.SALARY_AUDIT (
        employee_id, old_salary, new_salary,
        adjustment_reason, adjusted_by, adjusted_date
    ) VALUES (
        p_employee_id, v_current_salary, v_new_salary,
        p_reason, USER, SYSDATE
    );

    COMMIT;

    DBMS_OUTPUT.PUT_LINE('Salary updated for ' || v_employee_name || ': ' ||
                         TO_CHAR(v_current_salary) || ' -> ' || TO_CHAR(v_new_salary));

EXCEPTION
    WHEN NO_DATA_FOUND THEN
        RAISE_APPLICATION_ERROR(-20002, 'Employee not found: ' || TO_CHAR(p_employee_id));
    WHEN OTHERS THEN
        ROLLBACK;
        RAISE;
END PROCESS_SALARY_ADJUSTMENT;
/
